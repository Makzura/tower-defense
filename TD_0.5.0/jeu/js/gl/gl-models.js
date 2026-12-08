// ---------------------------------------------------------------------------
// The model registry the generated geometry files register themselves into.
//
// Each js/gl/models/*.js is a classic <script> that calls GLModels.register at
// load time. That is the whole loading strategy: no fetch, no XHR, no parser,
// no dependency -- because over file:// the first two are blocked outright and
// the game's hard constraint is that it opens by double-clicking a file.
//
// STORED COMPACT, EXPANDED ONCE. The exporter writes normals and colours PER
// TRIANGLE, not per vertex, because these models are flat-shaded -- every
// triangle genuinely has one normal and one colour, so storing three copies of
// each was 3.1x the file for identical output. Expanding is a single pass the
// first time a model is asked for, and the GL buffers are built once and kept.
//
// UPLOAD IS LAZY. A board with no Hive on it should not pay to upload a Hive.
// `mesh()` builds the buffers the first time it is called and returns the same
// object forever after.
// ---------------------------------------------------------------------------

var GLModels = (function () {
  "use strict";

  var models = Object.create(null);

  // sRGB -> linear. The same curve td_scene.srgb() applies in Blender, so a
  // colour makes the identical round trip on both sides of the pipeline.
  function toLinear(v) {
    return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  }

  function warbringerRestGround(data) {
    var ground = Infinity;
    var restBand = data.bandNames ? data.bandNames.indexOf("rest") : -1;
    var rest = restBand >= 0 ? data.bands[restBand][0] : 0;
    var pose = data.frames[rest];
    if (!pose) return 0;
    data.groups.forEach(function (group, index) {
      var transform = group.name === "world_fixed" ? null : pose[index];
      for (var i = 3 * group.first; i < 3 * (group.first + group.count); i += 3) {
        var z = data.positions[i + 2];
        if (transform) {
          z = transform[2] * data.positions[i] + transform[6] * data.positions[i + 1]
            + transform[10] * z + transform[14];
        }
        ground = Math.min(ground, z);
      }
    });
    return isFinite(ground) ? ground : 0;
  }

  function register(name, data) {
    models[name] = {
      name: name,
      raw: data,
      unitsToPx: data.unitsToPx || 1,
      actorScale: data.actorScale || 1,
      walkStride: data.walkStride || 0,
      walkFeet: data.walkFeet || [],
      mouthSocket: data.mouthSocket || null,
      restGround: /^warbringer-/.test(name) && data.frames ? warbringerRestGround(data) : 0,
      triangles: data.triangles || 0,
      // RIGID-GROUP ANIMATION. Geometry is stored once, in the local space of
      // whichever animated empty carries it; a frame is one 4x4 per group.
      // The alternative -- a copy of the mesh per frame -- was 2.8 MB for the
      // Rifleman's four-frame bolt cycle against 2 KB for this.
      groups: data.groups || [],
      frames: data.frames || [],
      // WHICH FRAMES ARE WHICH, when the exporter has said so.
      //
      // `[[first, count], ...]`, one pair per band; band 0 is the walk or
      // default cycle and any state bands follow it. A PAIR rather than a
      // length, so a reader never derives anything -- the whole class of
      // off-by-one this replaces came from readers computing band counts, and
      // two incompatible arithmetics already coexist in gl-world.js (enemies
      // index frame 0 as a walk frame; blubs and summoners reserve it as a rest
      // pose and count from `frames.length - 1`).
      //
      // ABSENT MEANS "THE EXPORTER DID NOT DECLARE THIS MODEL'S LAYOUT", NOT
      // "this model is unbanded". They are the same thing today and stop being
      // the same the moment a family the exporter does not emit for gets
      // banded. The documented fallback is the whole frame list.
      //
      // This line is load-bearing and was missing: the field shipped on eight
      // models and `register` did not copy it, so `m.bands` was undefined
      // everywhere and any reader would have silently taken the fallback on
      // every body while appearing to work.
      bands: data.bands || null,
      // HOW LONG THIS MODEL'S OWN LOOP LASTS, in seconds, for a body whose
      // animation is AUTHORED rather than solved -- the Farm's three imports
      // (tools/glb_to_animated.py). gl-world divides the world clock by it to
      // pick a frame; 0 or absent means "this model does not carry a loop",
      // and every reader of a solved cycle ignores it.
      //
      // COPIED EXPLICITLY, and the field above is why that sentence is here:
      // `bands` shipped on eight models while `register` quietly dropped it,
      // so every reader took the documented fallback and the whole thing
      // looked like it worked. A missing `loopSeconds` fails the same way --
      // the animation plays at a default rate nobody chose.
      loopSeconds: data.loopSeconds || 0,
      // A BAND'S LENGTH IN FRAMES SAYS NEITHER HOW LONG IT LASTS NOR WHAT IT
      // IS, so an animated model that carries more than one clip carries these
      // beside `bands`. `bandSeconds[i]` is that clip's duration and
      // `bandNames[i]` is its authored name -- `idle_work`, `produce_tick`,
      // `kill_capture`. gl-world matches on the NAME rather than on an index,
      // because an index silently points at a different clip the day a model
      // gains one. Copied explicitly, like everything else here.
      bandSeconds: data.bandSeconds || null,
      bandNames: data.bandNames || null,
      // WHERE EACH GROUP TURNS, in model units. Nothing in the animation needs
      // it -- frame matrices are model-space deltas -- but a RUNTIME pose does:
      // gl-world aims a scanner's eye by rotating its group about this point.
      pivots: data.pivots || null,
      sockets: data.sockets || null,
      skin: data.skin || null,
      expanded: null,
      gpu: null
    };
  }

  // Per-triangle normals and colours -> per-vertex, which is what a vertex
  // buffer wants.
  //
  // EMISSION IS KEPT, NOT FOLDED IN. It used to be added to the colour as a
  // floor so a lamp stayed bright with the sun off it, which is right for a
  // cigar and wrong for a weapon: the coil stages, the arc core, the aperture
  // and the breech orb are the parts that are SUPPOSED to brighten as the
  // thing winds up to fire. Carried as its own per-vertex channel, the shader
  // can drive them from the tower's firing cycle -- and because that is real
  // geometry being lit, it is occluded by the barrel in front of it, which the
  // canvas blobs this replaces never were.
  function expand(model) {
    if (model.expanded) return model.expanded;
    var raw = model.raw;
    var tris = model.triangles;
    var positions = new Float32Array(raw.positions);
    var normals = new Float32Array(tris * 9);
    var colors = new Float32Array(tris * 9);
    var emissive = new Float32Array(tris * 3);
    var maxEmit = 0;

    for (var t = 0; t < tris; t++) {
      var nx = raw.normals[t * 3], ny = raw.normals[t * 3 + 1],
          nz = raw.normals[t * 3 + 2];
      var c = raw.palette[raw.colourIndex[t]] || [0.8, 0.8, 0.8, 0];
      var emit = c[3] ? c[3] : 0;
      if (emit > maxEmit) maxEmit = emit;
      // The resting floor: an emissive material still reads as lit with the
      // sun off it, exactly as before. What is new is that the shader can
      // push it far past this.
      var floor = emit ? Math.min(1, emit * 0.16) : 0;
      // To LINEAR. The exporter writes the art board's sRGB values, and the
      // shader lights in linear and converts back once at the end -- see the
      // note in gl-renderer.js for what lighting sRGB directly did.
      var r = Math.min(1, toLinear(c[0]) + floor);
      var g = Math.min(1, toLinear(c[1]) + floor);
      var b = Math.min(1, toLinear(c[2]) + floor);
      for (var v = 0; v < 3; v++) {
        var i = t * 9 + v * 3;
        normals[i] = nx; normals[i + 1] = ny; normals[i + 2] = nz;
        colors[i] = r; colors[i + 1] = g; colors[i + 2] = b;
        emissive[t * 3 + v] = emit;
      }
    }
    // HOW TALL THIS THING ACTUALLY IS, in Blender units.
    //
    // Anything drawn ABOVE a model -- a health bar, a hover card -- needs the
    // model's real top, and there is no other honest source for it. The first
    // version used the tower's `footprintPx`, which measures how much GROUND it
    // occupies: a Rifleman's footprint is 11.7 and he stands 64 px tall, so his
    // bar was painted across his waist, a dark bar on a dark coat. It read as
    // missing because in practice it was.
    var top = 0;
    for (var q = 2; q < positions.length; q += 3) {
      if (positions[q] > top) top = positions[q];
    }
    model.top = top;

    var arrays = { positions: positions, normals: normals, colors: colors,
                   emissive: emissive };
    // Split off whatever on this model belongs to the map rather than to the
    // tower, so the world pass can draw it without the aiming yaw.
    arrays.fixedVerts = (typeof GLParts !== "undefined")
      ? GLParts.split(model.name, model, arrays) : 0;
    arrays.hasEmissive = maxEmit > 0;
    model.expanded = arrays;
    // THE VERTEX POSITIONS, ON THE MODEL, WHERE EVERY READER ALREADY LOOKS FOR
    // THEM -- and they were not there.
    //
    // `get()` hands back this object, and two callers in gl-world.js read
    // `m.positions` off it: `bodyExtentRadii`, which sizes the translucent
    // shield shell, and the Vanguard's `shardsOf`, which measures where each
    // loose shield fragment sits. The field never existed. `expand` built the
    // array, stored it under `expanded`, and nulled `raw` -- so `m.positions`
    // was `undefined` on every model in the library.
    //
    // IT FAILED IN THE TWO OPPOSITE WAYS ONE MISSING FIELD CAN. `bodyExtentRadii`
    // guards with `if (!m.positions) return null` and its caller has a
    // fallback, so every shield bubble in the game has been drawn at the
    // stand-in size meant for bodies with NO MESH AT ALL -- 1.0 plan radii and
    // 2.2 top -- while thirty lines of comment beside it explain how the
    // measurement is cached per model. Nothing threw, nothing was reported, and
    // the sphere-sized bubble on a Bulwark looked deliberate. `shardsOf` has no
    // fallback and threw on the first frame, which is the only reason this was
    // found at all.
    //
    // Assigned here rather than at `register` because the array does not exist
    // until `expand` runs, and `get()` always runs it.
    model.positions = arrays.positions;
    // The compact source is dead weight once expanded, and these are the
    // largest objects on the page.
    if (model.skin) {
      var skin = model.skin;
      skin.skinned = new Float32Array(skin.vertices.length);
      skin.positions = new Float32Array(positions.length);
      skin.normals = new Float32Array(normals.length);
      skin.frame = -1;
    }
    model.raw = null;
    return arrays;
  }

  function mesh(renderer, name) {
    var model = models[name];
    if (!model) return null;
    if (!model.gpu) {
      var e = expand(model);
      model.gpu = renderer.mesh(e.positions, e.normals, e.colors, e.emissive);
      model.gpu.unitsToPx = model.unitsToPx;
      model.gpu.triangles = model.triangles;
      // Where the map ends and the tower begins, in vertices. The world pass
      // draws [0, fixedVerts) without the aiming yaw.
      model.gpu.fixedVerts = e.fixedVerts || 0;
      model.gpu.hasEmissive = !!e.hasEmissive;
      model.gpu.top = model.top;
      model.fixedVerts = model.gpu.fixedVerts;
    }
    return model.gpu;
  }

  function poseSkin(renderer, model, frame) {
    var skin = model.skin;
    var sample = typeof frame === "object" ? frame : null;
    frame = Math.max(0, Math.min(model.frames.length - 1, (sample ? sample.first : frame) | 0));
    var amount = sample ? sample.mix : 0;
    var next = sample ? sample.next : frame;
    var plants = sample && sample.plants;
    if (!plants && !skin.plants && skin.frame === frame && skin.next === next && skin.mix === amount) return;
    var pose = model.frames[frame];
    if (amount > 0 || plants) {
      var other = model.frames[next];
      var blended = skin.blended || (skin.blended = new Float32Array(pose.length));
      for (var entry = 0; entry < pose.length; entry++) {
        blended[entry] = pose[entry] + (other[entry] - pose[entry]) * amount;
      }
      pose = blended;
    }
    if (plants) {
      for (var p = 0; p < plants.length; p++) {
        var plant = plants[p];
        var c = Math.cos(plant.turn), s = Math.sin(plant.turn);
        for (var j = 0; j < plant.joints.length; j++) {
          var row = plant.joints[j] * 12;
          var locked = plant.matrices[j];
          for (var col = 0; col < 4; col++) {
            var px = locked[col], py = locked[4 + col];
            pose[row + col] = c * px - s * py;
            pose[row + 4 + col] = s * px + c * py;
            pose[row + 8 + col] = locked[8 + col];
          }
          pose[row + 3] += plant.to[0] - c * plant.anchor[0] + s * plant.anchor[1];
          pose[row + 7] += plant.to[1] - s * plant.anchor[0] - c * plant.anchor[1];
          pose[row + 11] += plant.to[2] - plant.anchor[2];
        }
        var shin = plant.shin * 12;
        pose[shin + 3] += (plant.to[0] - plant.from[0]) * .35;
        pose[shin + 7] += (plant.to[1] - plant.from[1]) * .35;
        pose[shin + 11] += (plant.to[2] - plant.from[2]) * .35;
      }
    }
    var vertices = skin.vertices;
    var skinned = skin.skinned;
    for (var v = 0, influence = 0; v < vertices.length; v += 3, influence += 4) {
      var x = vertices[v], y = vertices[v + 1], z = vertices[v + 2];
      var dx = 0, dy = 0, dz = 0;
      for (var i = influence; i < influence + 4; i++) {
        var weight = skin.weights[i];
        if (!weight) continue;
        var k = skin.joints[i] * 12;
        dx += weight * (pose[k] * x + pose[k + 1] * y + pose[k + 2] * z + pose[k + 3]);
        dy += weight * (pose[k + 4] * x + pose[k + 5] * y + pose[k + 6] * z + pose[k + 7]);
        dz += weight * (pose[k + 8] * x + pose[k + 9] * y + pose[k + 10] * z + pose[k + 11]);
      }
      skinned[v] = dx;
      skinned[v + 1] = dy;
      skinned[v + 2] = dz;
    }

    var positions = skin.positions;
    var normals = skin.normals;
    for (var c = 0; c < skin.indices.length; c++) {
      var src = skin.indices[c] * 3, dst = c * 3;
      positions[dst] = skinned[src];
      positions[dst + 1] = skinned[src + 1];
      positions[dst + 2] = skinned[src + 2];
    }
    // The game lights flat triangles, so use the normal of the deformed face.
    for (var t = 0; t < positions.length; t += 9) {
      var ux = positions[t + 3] - positions[t];
      var uy = positions[t + 4] - positions[t + 1];
      var uz = positions[t + 5] - positions[t + 2];
      var vx = positions[t + 6] - positions[t];
      var vy = positions[t + 7] - positions[t + 1];
      var vz = positions[t + 8] - positions[t + 2];
      var nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      var length = Math.sqrt(nx * nx + ny * ny + nz * nz) || 1;
      for (var n = t; n < t + 9; n += 3) {
        normals[n] = nx / length;
        normals[n + 1] = ny / length;
        normals[n + 2] = nz / length;
      }
    }
    renderer.updateMeshPose(model.gpu, positions, normals);
    skin.frame = frame;
    skin.next = next;
    skin.plants = plants;
    skin.mix = amount;
  }

  // Everything a caller needs to draw one instance, animated or not.
  function get(renderer, name) {
    var model = models[name];
    if (!model) return null;
    if (!mesh(renderer, name)) return null;
    return model;
  }

  return {
    register: register,
    poseSkin: poseSkin,
    get: get,
    mesh: mesh,
    has: function (name) { return !!models[name]; },
    names: function () { return Object.keys(models); },
    triangles: function (name) {
      return models[name] ? models[name].triangles : 0;
    },
    // Blender units -> board pixels for a given model, so a caller never has
    // to know the constant.
    unitsToPx: function (name) {
      return models[name] ? models[name].unitsToPx : 1;
    }
  };
})();
