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

  function warbringerBounds(data) {
    var radiusSquared = 0;
    var ground = Infinity;
    var restBand = data.bandNames ? data.bandNames.indexOf("rest") : -1;
    var rest = restBand >= 0 ? data.bands[restBand][0] : 0;
    data.frames.forEach(function (pose, frame) {
      data.groups.forEach(function (group, index) {
        var transform = group.name === "world_fixed" ? null : pose[index];
        for (var i = 3 * group.first; i < 3 * (group.first + group.count); i += 3) {
          var x = data.positions[i], y = data.positions[i + 1], z = data.positions[i + 2];
          if (transform) {
            var posedX = transform[0] * x + transform[4] * y + transform[8] * z + transform[12];
            var posedY = transform[1] * x + transform[5] * y + transform[9] * z + transform[13];
            z = transform[2] * x + transform[6] * y + transform[10] * z + transform[14];
            x = posedX;
            y = posedY;
          }
          radiusSquared = Math.max(radiusSquared, x * x + y * y);
          if (frame === rest) ground = Math.min(ground, z);
        }
      });
    });
    return { radius: Math.sqrt(radiusSquared), ground: isFinite(ground) ? ground : 0 };
  }

  function register(name, data) {
    var fit = /^warbringer-/.test(name) && data.frames ? warbringerBounds(data) : null;
    models[name] = {
      name: name,
      raw: data,
      unitsToPx: data.unitsToPx || 1,
      footprintRadius: fit ? fit.radius : 0,
      restGround: fit ? fit.ground : 0,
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

  // Everything a caller needs to draw one instance, animated or not.
  function get(renderer, name) {
    var model = models[name];
    if (!model) return null;
    if (!mesh(renderer, name)) return null;
    return model;
  }

  return {
    register: register,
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
