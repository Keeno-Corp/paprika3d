// One onBeforeCompile helper that injects wind, banded toon light, subsurface backlight, rim, warm shadow fill,
// puff normals, leaf flecks and painterly bark into a built-in three material (from ghibli-threejs's
// threejs-ghibli-toon-shading, tested there on three r186 and here on r187). paprika3d adds two options:
// `paint` (broad brush strokes in the light, from xymeow/three-anime-style) and `cel` (a painted cool shadow band
// and a stepped rim, from Jasbenben/cel-toon-3d).
// Adapt: the uniform values in U, sunLum() = luminance of your sun colour x intensity, and the option expressions
// you pass per material. Free-form hooks: vertexPars, vertexBegin, fragmentPars, color (after color_fragment),
// normal (after normal_fragment_maps), uniforms (per material, override U), onShader(sh).
//
//   patch(mat, { toon:true, puff:true, sss:true, rim:true, flecks:true, wind:'clamp((position.y-2.)*.06,0.,.6)*.22', flutter:'.55' })
//   mesh.customDepthMaterial = patch(new THREE.MeshDepthMaterial({ depthPacking:THREE.RGBADepthPacking, side:THREE.DoubleSide,
//                                    map:mat.map, alphaTest:mat.alphaTest }), { wind:..., flutter:... })   // same wind!
//   patch(barkMat, { toon:true, bark:'vLocal.y' })
//   patch(groundMat, { toon:true, paint:true })          // painted scenery
//   patch(clothMat, { toon:true, cel:true, uniforms:{ uBands:{ value:2 }, uSoft:{ value:.04 } } })   // cel characters
import * as THREE from 'three';

export const U = {
  uTime:{ value:0 }, uWind:{ value:1 }, uSunLum:{ value:1 },
  uPuff:{ value:.72 }, uBands:{ value:3 }, uSoft:{ value:.10 }, uToonMix:{ value:.85 },
  uSss:{ value:.55 }, uSssColor:{ value:new THREE.Color(0xd6ff6a) },
  uRim:{ value:.30 }, uRimColor:{ value:new THREE.Color(0xbfff8a) },
  uFleck:{ value:.55 }, uFleckScale:{ value:3.2 },
  uSway:{ value:1 }, uFlutter:{ value:.035 },
  uBarkWarm:{ value:new THREE.Color(0x8a5a36) }, uBarkWarmMix:{ value:.35 }, uBarkGrain:{ value:.45 },
  uBarkRootAO:{ value:.45 }, uBarkCanopyAO:{ value:.30 },
  uShadowFill:{ value:new THREE.Color(0xffb27a) }, uShadowFillK:{ value:.14 },
  // paprika3d: painted scenery (three-anime-style) and cel bands (cel-toon-3d)
  uBrush:{ value:null }, uPaint:{ value:.7 }, uPaintScale:{ value:.24 },
  uShadowTint:{ value:new THREE.Color(0x6a78c0) }, uShadowTintK:{ value:.5 }, uCelEdge:{ value:.58 },
  uCelRim:{ value:new THREE.Color(0xfff4dc) }, uCelRimK:{ value:.22 }, uRimCut:{ value:.24 },
};

const PARS = /* glsl */`
  uniform float uPuff, uBands, uSoft, uToonMix, uSss, uRim, uFleck, uFleckScale, uBarkWarmMix, uBarkGrain, uBarkRootAO, uBarkCanopyAO, uShadowFillK, uSunLum;
  uniform vec3 uSssColor, uRimColor, uBarkWarm, uShadowFill;
  uniform sampler2D uBrush; uniform float uRimCut, uPaint, uPaintScale, uShadowTintK, uCelEdge, uCelRimK; uniform vec3 uShadowTint, uCelRim;`;

// value noise with no divisions: no Inf specks
export const GLSL_NOISE = /* glsl */`
  float h21(vec2 p){ p=fract(p*vec2(123.34,456.21)); p+=dot(p,p+45.32); return fract(p.x*p.y); }
  float vn(vec2 p){ vec2 i=floor(p), f=fract(p); vec2 u=f*f*(3.-2.*f);
    return mix(mix(h21(i),h21(i+vec2(1,0)),u.x), mix(h21(i+vec2(0,1)),h21(i+vec2(1,1)),u.x), u.y); }
  float fbm2(vec2 p){ float s=0., a=.5; for(int i=0;i<5;i++){ s+=a*vn(p); p=p*2.03+vec2(17.1,9.7); a*=.5; } return s/.97; }
  float h31(vec3 p){ p=fract(p*vec3(.1031,.1030,.0973)); p+=dot(p,p.yxz+33.33); return fract((p.x+p.y)*p.z); }
  float vn3(vec3 p){ vec3 i=floor(p), f=fract(p); vec3 u=f*f*(3.-2.*f);
    return mix(mix(mix(h31(i),h31(i+vec3(1,0,0)),u.x), mix(h31(i+vec3(0,1,0)),h31(i+vec3(1,1,0)),u.x), u.y),
               mix(mix(h31(i+vec3(0,0,1)),h31(i+vec3(1,0,1)),u.x), mix(h31(i+vec3(0,1,1)),h31(i+vec3(1,1,1)),u.x), u.y), u.z); }
  float fbm3(vec3 p){ float s=0., a=.5; for(int i=0;i<4;i++){ s+=a*vn3(p); p=p*2.07+vec3(11.3,7.1,5.9); a*=.5; } return s/.9375; }`;

// w = slow sway weight (by height), fw = high-frequency flutter weight (outer leaf edges). World space.
const GLSL_WIND = /* glsl */`
  vec3 windOffset(vec3 wp, float w, float fw){
    float t = uTime;
    float gust = .55 + .45*sin(t*.35 + wp.x*.05)*sin(t*.23 + wp.z*.07);
    float sway = sin(t*1.6 + wp.x*.55 + wp.z*.35) + .35*sin(t*3.7 + wp.x*1.9 - wp.z*1.3);
    vec3 o = vec3(.55, 0., .35)*sway*gust*w*uSway;
    float fl = sin(t*6.3 + wp.x*7.1 + wp.y*4.3 + wp.z*5.7)*(.55 + .45*sin(t*2.9 + wp.z*3.1 + wp.x*1.7));
    o += vec3(.5, .8, .5)*fl*fw*uFlutter*(.4 + .6*gust);
    return o*uWind; }`;

// Must be injected AFTER lights_physical_pars_fragment (needs PhysicalMaterial + RE_Direct_Physical).
const GLSL_LIT = /* glsl */`
  float toonRamp(float x){ float n = max(uBands, 1.); float s = pow(x, .85)*n; float f = floor(s);   // no stronger gamma: washes out
    float t = smoothstep(.5-uSoft, .5+uSoft, fract(s)); return mix(x, clamp((f+t)/n, 0., 1.), uToonMix); }
  // three-anime-style's broad brush: a sparse stroke atlas sampled triplanar in world space, centred on 0
  float brushAt(vec3 n){
    vec3 wn = inverseTransformDirection(n, viewMatrix);
    vec3 b = pow(abs(wn), vec3(4.)); b /= max(dot(b, vec3(1.)), 1e-4);
    vec3 p = vWPos*uPaintScale;
    vec3 s = vec3(texture2D(uBrush, p.zy + vec2(.17,.31)).r, texture2D(uBrush, p.xz + vec2(.43,.19)).r, texture2D(uBrush, p.xy + vec2(.27,.61)).r);
    return dot(s, b) - 128./255.; }
  float gLit = 0.;   // NdotL x shadow of the sun, read by the fill pass
  void RE_Direct_Toon(const in IncidentLight dl, const in vec3 gp, const in vec3 gn, const in vec3 gv, const in vec3 gcn, const in PhysicalMaterial m, inout ReflectedLight rl){
    float ndl = saturate(dot(gn, dl.direction));
    gLit = max(gLit, ndl*saturate(dot(dl.color, vec3(.2126,.7152,.0722))/max(uSunLum, 1e-3)));
    IncidentLight tl = dl;
    float target = ndl;
    #ifdef G_PAINT
      float hv = dot(gn, dl.direction)*.5 + .5;                  // strokes gather around the terminator
      hv = clamp(hv + brushAt(gn)*.55*uPaint*(1. - smoothstep(.15, .48, abs(hv - .53))), 0., 1.);
      target = saturate(hv*2. - 1.);
    #endif
    #ifdef G_TOON
      target = toonRamp(target);
    #endif
    #if defined( G_TOON ) || defined( G_PAINT )
      tl.color *= clamp(target/max(ndl, 1e-3), 0., 4.);         // RE_Direct re-applies the cosine: the band replaces it
    #endif
    RE_Direct_Physical(tl, gp, gn, gv, gcn, m, rl);              // specular/clearcoat/sheen + soft PCF shadows untouched
    #ifdef G_SSS
      float back = pow(saturate(dot(-gv, dl.direction)), 3.)*uSss;
      rl.directDiffuse += back*dl.color*uSssColor*m.diffuseColor;
    #endif
  }`;

export function patch(mat, o){
  const key = JSON.stringify(o, (k, v) => typeof v === 'function' ? String(v) : k === 'uniforms' ? Object.keys(v) : v);
  mat.customProgramCacheKey = () => key;           // otherwise differently patched materials share one program
  const fill = o.fill !== false;
  mat.onBeforeCompile = sh => {
    Object.assign(sh.uniforms, U, o.uniforms || {});
    sh.vertexShader = sh.vertexShader
      .replace('#include <common>', `#include <common>
        uniform float uTime, uWind, uSway, uFlutter; varying vec3 vWPos; varying vec3 vLocal; ${GLSL_NOISE} ${GLSL_WIND}
        ${o.puff ? 'attribute vec3 clusterCenter; varying vec3 vSphN;' : ''}
        ${o.vertexPars || ''}`)
      .replace('#include <begin_vertex>', `#include <begin_vertex>
        vLocal = position;
        ${o.vertexBegin || ''}`)
      .replace('#include <beginnormal_vertex>', `#include <beginnormal_vertex>
        ${o.puff ? `{ vec3 d = position - clusterCenter; vec3 sN = dot(d,d) > 1e-8 ? normalize(d) : objectNormal;
          #ifdef USE_INSTANCING
            sN = mat3(instanceMatrix)*sN;
          #endif
          vSphN = normalize(normalMatrix*sN); }` : ''}`)
      .replace('#include <project_vertex>', `
        vec4 mvPosition = vec4(transformed, 1.0);
        #ifdef USE_INSTANCING
          mvPosition = instanceMatrix*mvPosition;
        #endif
        vec4 wPos = modelMatrix*mvPosition;
        ${o.wind || o.flutter ? `wPos.xyz += windOffset(wPos.xyz, ${o.wind || '0.'}, ${o.flutter || '0.'});` : ''}
        vWPos = wPos.xyz;
        mvPosition = viewMatrix*wPos;
        gl_Position = projectionMatrix*mvPosition;`)
      .replace('#include <worldpos_vertex>', `
        #if defined( USE_SHADOWMAP ) || defined( USE_ENVMAP ) || defined( DISTANCE ) || defined ( USE_TRANSMISSION ) || NUM_SPOT_LIGHT_COORDS > 0
          vec4 worldPosition = wPos;
        #endif`);
    if (!sh.fragmentShader.includes('#include <common>')) return;
    sh.fragmentShader = sh.fragmentShader.replace('#include <common>', `#include <common>
      ${o.toon ? '#define G_TOON' : ''}
      ${o.sss ? '#define G_SSS' : ''}
      ${o.paint ? '#define G_PAINT' : ''}
      uniform float uTime; varying vec3 vWPos; varying vec3 vLocal; ${PARS} ${GLSL_NOISE} ${o.puff ? 'varying vec3 vSphN;' : ''}
      ${o.fragmentPars || ''}`);   // each #define on its own line: upstream's one-line list left G_SSS undefined
    if (!sh.fragmentShader.includes('lights_physical_pars_fragment')) return;   // depth materials stop here
    if (o.paint && !U.uBrush.value) U.uBrush.value = brushTexture();
    if (o.toon || o.sss || o.paint || fill) sh.fragmentShader = sh.fragmentShader
      .replace('#include <lights_physical_pars_fragment>', `#include <lights_physical_pars_fragment>
        ${GLSL_LIT}`)
      .replace('#include <lights_fragment_begin>',
        THREE.ShaderChunk.lights_fragment_begin.replaceAll('RE_Direct( directLight,', 'RE_Direct_Toon( directLight,'))
      .replace('#include <lights_fragment_end>', `#include <lights_fragment_end>
        {
          ${fill ? 'reflectedLight.indirectDiffuse += BRDF_Lambert(diffuseColor.rgb)*uShadowFill*uShadowFillK*(1. - gLit)*PI;' : ''}
          ${o.rim ? `#if NUM_DIR_LIGHTS > 0
            float rimF = pow(1. - saturate(dot(normal, geometryViewDir)), 3.)*uRim*(.3 + .7*saturate(dot(normal, directionalLights[0].direction) + .3));
            reflectedLight.indirectDiffuse += uRimColor*rimF*(.4 + diffuseColor.rgb);
          #endif` : ''}
        }`);
    if (o.color || o.flecks || o.bark) sh.fragmentShader = sh.fragmentShader.replace('#include <color_fragment>', `#include <color_fragment>
      ${o.flecks ? `{ vec3 fp = vLocal*uFleckScale; float f1 = vn3(fp*2.3), f2 = fbm3(fp*.55 + 7.3);
        diffuseColor.rgb *= 1. - .35*uFleck*smoothstep(.35, .65, f2);
        diffuseColor.rgb = mix(diffuseColor.rgb, diffuseColor.rgb*vec3(1.55,1.45,.65) + vec3(.06,.08,0.), uFleck*smoothstep(.66, .84, f1)); }` : ''}
      ${o.bark ? `{ float hh = ${o.bark};
        float g1 = vn(vec2((vLocal.x + vLocal.z)*7., vLocal.y*.9)), g2 = fbm2(vec2((vLocal.x - vLocal.z)*3.5, vLocal.y*.45));
        diffuseColor.rgb = mix(diffuseColor.rgb, uBarkWarm, uBarkWarmMix);
        diffuseColor.rgb *= 1. + (g2 - .5)*uBarkGrain*1.6 + (g1 - .5)*uBarkGrain*.7;
        diffuseColor.rgb *= mix(1. - uBarkRootAO, 1., smoothstep(0., 1.8, hh));
        diffuseColor.rgb *= mix(1., 1. - uBarkCanopyAO, smoothstep(3.2, 6.5, hh)); }` : ''}
      ${o.color || ''}`);
    if (o.puff || o.normal) sh.fragmentShader = sh.fragmentShader.replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
      ${o.puff ? 'normal = normalize(mix(normal, normalize(vSphN), uPuff));   // after the card\'s double-sided flip' : ''}
      ${o.normal || ''}`);
    // cel-toon-3d: shadow band painted toward a cool colour (never a grey multiply), and a hard stepped rim
    if (o.cel) sh.fragmentShader = sh.fragmentShader.replace('#include <opaque_fragment>', `{
        float ctBase = max(dot(diffuseColor.rgb, vec3(.3333)), .003);
        float ctShade = dot(outgoingLight, vec3(.3333))/ctBase;
        float ctShadow = 1. - smoothstep(uCelEdge - .03, uCelEdge + .03, ctShade);
        outgoingLight = mix(outgoingLight, outgoingLight*uShadowTint*1.7, ctShadow*uShadowTintK);
        float ctRim = 1. - clamp(dot(normal, normalize(vViewPosition)), 0., 1.);
        outgoingLight += uCelRim*step(.66, ctRim)*uCelRimK*(.35 + ctBase);
      }
      #include <opaque_fragment>`);
    o.onShader?.(sh);
  };
  return mat;
}

// A ragged, lobed outline cut into a lumpy canopy core (ghibli-threejs's canopy-rim.glsl), passed as `normal`
// so it runs after the puff blend. Higher uRimCut (.24) = fuller silhouette. With leaf cards in the same mesh, give
// them an `aCard` attribute of 1 and pass fragmentPars '#define G_CARDS\nvarying float vCard;' (see the template).
export const CANOPY_RIM = /* glsl */`{
  vec3 Vv = normalize(vViewPosition);
  float rim = 1. - abs(dot(normalize(normal), Vv));          // 0 facing the eye, 1 at the silhouette
  float lobes = fbm3(vLocal*2.6 + 1.7), ln = lobes*.7 + vn3(vLocal*9.)*.3;
  #ifdef G_CARDS
    bool core = vCard < .5;                                   // leaf cards on the clumps keep their shape
  #else
    bool core = true;
  #endif
  if (core && rim > uRimCut + .62*ln) discard;                // ragged, lobed outline instead of a balloon
  diffuseColor.rgb *= .72 + .42*smoothstep(.32, .68, lobes);  // clumps catch the light, gaps between them sink
}`;

// three-anime-style's createBrushTexture: a fixed atlas of sparse, broad brush marks (grey 128 = no change).
export function brushTexture(seed = 517){
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 512;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = 'rgb(128,128,128)'; ctx.fillRect(0, 0, 512, 512);
  let state = seed >>> 0;
  const random = () => (state = (Math.imul(state, 1664525) + 1013904223) >>> 0) / 4294967296;
  for (let i = 0; i < 32; i++){
    const x = random()*512, y = random()*512, length = 60 + random()*125, width = 14 + random()*30, angle = (random() - .5)*.55;
    const value = i % 2 ? 184 : 72, bend = (random() - .5)*width*.55;
    for (const sx of [-512, 0, 512]) for (const sy of [-512, 0, 512]){
      ctx.save(); ctx.translate(x + sx, y + sy); ctx.rotate(angle);
      ctx.fillStyle = `rgb(${value},${value},${value})`; ctx.globalAlpha = .4; ctx.filter = 'blur(3px)';
      ctx.beginPath();
      ctx.moveTo(-length*.48, -width*.25);
      ctx.bezierCurveTo(-length*.2, -width*.52 + bend, length*.24, -width*.44, length*.5, -width*.18);
      ctx.lineTo(length*.44, width*.3);
      ctx.bezierCurveTo(length*.16, width*.49, -length*.2, width*.4 + bend, -length*.5, width*.22);
      ctx.closePath(); ctx.fill(); ctx.restore();
    }
  }
  const t = new THREE.CanvasTexture(canvas);
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.minFilter = THREE.LinearMipmapLinearFilter; t.magFilter = THREE.LinearFilter;
  return t;
}

// k-means over leaf-card triangles: a per-vertex `clusterCenter` (object space) so baked GLB foliage, which carries
// no clump data, can use puff normals. Per TRIANGLE so a card never straddles two clusters; ~36 per leaf mesh.
export function addClusterCenters(geo, K = 36, rand = mulberry32(11)){
  const p = geo.attributes.position, idx = geo.index, n = p.count;
  const tri = idx ? idx.count/3 : n/3, cen = new Float32Array(tri*3);
  for (let t=0;t<tri;t++){ let x=0,y=0,z=0;
    for (let k=0;k<3;k++){ const i = idx ? idx.getX(t*3+k) : t*3+k; x+=p.getX(i); y+=p.getY(i); z+=p.getZ(i); }
    cen[t*3]=x/3; cen[t*3+1]=y/3; cen[t*3+2]=z/3; }
  const C = new Float32Array(K*3), sum = new Float32Array(K*3), cnt = new Int32Array(K), asg = new Int32Array(tri);
  for (let k=0;k<K;k++){ const t = (rand()*tri)|0; C.set(cen.subarray(t*3, t*3+3), k*3); }
  for (let it=0; it<10; it++){
    sum.fill(0); cnt.fill(0);
    for (let t=0;t<tri;t++){ const x=cen[t*3], y=cen[t*3+1], z=cen[t*3+2]; let best=0, bd=1e9;
      for (let k=0;k<K;k++){ const dx=x-C[k*3], dy=y-C[k*3+1], dz=z-C[k*3+2], d=dx*dx+dy*dy+dz*dz; if (d<bd){ bd=d; best=k; } }
      asg[t]=best; sum[best*3]+=x; sum[best*3+1]+=y; sum[best*3+2]+=z; cnt[best]++; }
    for (let k=0;k<K;k++) if (cnt[k]){ C[k*3]=sum[k*3]/cnt[k]; C[k*3+1]=sum[k*3+1]/cnt[k]; C[k*3+2]=sum[k*3+2]/cnt[k]; }
  }
  const out = new Float32Array(n*3);
  for (let t=0;t<tri;t++) for (let k=0;k<3;k++){ const i = idx ? idx.getX(t*3+k) : t*3+k; out.set(C.subarray(asg[t]*3, asg[t]*3+3), i*3); }
  geo.setAttribute('clusterCenter', new THREE.BufferAttribute(out, 3));
}

export function mulberry32(a){ return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a);
  t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
