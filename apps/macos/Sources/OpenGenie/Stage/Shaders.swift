import Foundation

/// Metal shader source, compiled at runtime (works without the Xcode metal toolchain).
enum Shaders {
    static let source = """
    #include <metal_stdlib>
    using namespace metal;

    // ---------------------------------------------------------------- Aura
    struct AuraUniforms {
        float2 size;          // view size in points
        float  time;
        float  baseAlpha;     // overall band opacity
        float  sigma;         // bloom radius (pt)
        float  coreAlpha;     // bright core line strength
        float  flow;          // palette phase offset
        float  cornerRadius;
        float4 notch;         // x0, x1, height, radius  (height 0 = no notch)
        float4 c0; float4 c1; float4 c2; float4 c3;
        float4 lobe0; float4 lobe1; float4 lobe2; float4 lobe3;   // x, y, radius, strength
        int    lobeCount;
        float  bottomBias;    // 1 = only the bottom edge glows (ambient)
        float  pad0; float pad1;
    };

    struct AuraOut { float4 pos [[position]]; float2 p; };

    vertex AuraOut aura_vertex(uint vid [[vertex_id]],
                               constant float2 *verts [[buffer(0)]],
                               constant AuraUniforms &u [[buffer(1)]]) {
        float2 p = verts[vid];
        AuraOut o;
        o.p = p;
        o.pos = float4(p.x / u.size.x * 2.0 - 1.0, 1.0 - p.y / u.size.y * 2.0, 0.0, 1.0);
        return o;
    }

    static float sdRoundBox(float2 p, float2 c, float2 b, float r) {
        float2 q = abs(p - c) - b + r;
        return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
    }

    static float3 auraPalette(float t, constant AuraUniforms &u) {
        float x = fract(t) * 4.0;
        int i = int(floor(x));
        float f = smoothstep(0.0, 1.0, fract(x));
        float3 a = (i == 0) ? u.c0.rgb : (i == 1) ? u.c1.rgb : (i == 2) ? u.c2.rgb : u.c3.rgb;
        float3 b = (i == 0) ? u.c1.rgb : (i == 1) ? u.c2.rgb : (i == 2) ? u.c3.rgb : u.c0.rgb;
        return mix(a, b, f);
    }

    static float lobeAt(float2 p, float4 L) {
        float d = distance(p, L.xy);
        return L.w * exp(-(d * d) / (2.0 * L.z * L.z));
    }

    fragment float4 aura_fragment(AuraOut in [[stage_in]], constant AuraUniforms &u [[buffer(1)]]) {
        float2 p = in.p;
        float2 h = u.size * 0.5;
        // Soft-min of the distances to each edge (and to the notch) gives rounded, crease-free iso-lines.
        const float k = 11.0;
        float acc = exp(-p.x / k) + exp(-(u.size.x - p.x) / k) + exp(-p.y / k) + exp(-(u.size.y - p.y) / k);
        if (u.notch.z > 0.0) {
            float2 nc = float2((u.notch.x + u.notch.y) * 0.5, 0.0);
            float2 nb = float2((u.notch.y - u.notch.x) * 0.5, u.notch.z);
            float sdn = sdRoundBox(p, nc, nb, u.notch.w);
            if (sdn < 0.0) return float4(0.0);          // inside the camera housing: nothing to draw
            acc += exp(-sdn / k);
        }
        float d = max(-k * log(max(acc, 1e-30)), 0.0);
        float2 q = p - h;
        float ang = atan2(q.y, q.x) / 6.2831853 + 0.5;
        float wob = 1.0 + 0.22 * sin(ang * 18.85 + u.time * 0.6) * sin(ang * 31.4 - u.time * 0.37);
        float sigma = max(u.sigma * wob, 0.5);
        float bloom = exp(-d / sigma);
        float core = smoothstep(1.8, 0.3, d);
        float bottomW = mix(1.0, smoothstep(u.size.y * 0.55, u.size.y, p.y), u.bottomBias);

        float lob = 0.0;
        if (u.lobeCount > 0) lob += lobeAt(p, u.lobe0);
        if (u.lobeCount > 1) lob += lobeAt(p, u.lobe1);
        if (u.lobeCount > 2) lob += lobeAt(p, u.lobe2);
        if (u.lobeCount > 3) lob += lobeAt(p, u.lobe3);
        float bloomL = exp(-d / (sigma * 1.9));

        float a = u.baseAlpha * bottomW * (bloom * 0.85 + core * u.coreAlpha)
                + lob * (bloomL * 0.9 + core * 0.55);
        a = clamp(a, 0.0, 0.92);
        float3 col = auraPalette(ang + u.flow, u);
        col = mix(col, float3(1.0), core * 0.35);
        return float4(col * a, a);
    }

    // ---------------------------------------------------------------- Dust
    struct DustInstance {
        float2 pos;      // global points
        float2 dir;      // unit direction of travel
        float  size;     // core size (pt)
        float  stretch;  // 0..2 motion stretch
        float  alpha;
        float  glow;     // glow radius (pt)
        float4 color;    // glow tint (rgb), w = brightness boost
    };
    struct DustUniforms { float2 size; float2 origin; float time; float ink; };

    struct DustOut {
        float4 pos [[position]];
        float2 local;
        float  halfAlong;
        float  halfPerp;
        float  alpha;
        float  glow;
        float4 color;
        float  ink;
    };

    vertex DustOut dust_vertex(uint vid [[vertex_id]], uint iid [[instance_id]],
                               constant DustInstance *inst [[buffer(0)]],
                               constant DustUniforms &u [[buffer(1)]]) {
        const float2 corners[6] = { float2(-1,-1), float2(1,-1), float2(-1,1),
                                    float2(1,-1),  float2(1,1),  float2(-1,1) };
        DustInstance d = inst[iid];
        float2 c = corners[vid];
        float hs = d.size * 0.5;
        float ha = hs * (1.0 + d.stretch);
        float hp = hs * (1.0 - 0.25 * min(d.stretch, 1.0));
        float g = d.glow;
        float2 dir = d.dir;
        float2 perp = float2(-dir.y, dir.x);
        float2 local = float2(c.x * (ha + g), c.y * (hp + g));
        float2 world = d.pos - u.origin + dir * local.x + perp * local.y;
        DustOut o;
        o.pos = float4(world.x / u.size.x * 2.0 - 1.0, 1.0 - world.y / u.size.y * 2.0, 0.0, 1.0);
        o.local = local; o.halfAlong = ha; o.halfPerp = hp;
        o.alpha = d.alpha; o.glow = g; o.color = d.color; o.ink = u.ink;
        return o;
    }

    fragment float4 dust_fragment(DustOut in [[stage_in]]) {
        float2 q = abs(in.local) - float2(in.halfAlong, in.halfPerp) + 0.6;
        float sd = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - 0.6;
        float coreA = smoothstep(0.5, -0.5, sd);
        float rim = smoothstep(-0.9, -0.1, sd) * coreA;
        float boost = in.color.w;
        if (boost < -1.0) {
            // cut-out pixel (Genie's eyes): the backdrop's tone, drawn over the body, with a soft edge that swallows
            // the neighbours' glow so the hole reads clearly
            float3 cutCol = mix(float3(0.03, 0.035, 0.055), float3(0.985, 0.985, 0.995), in.ink);
            float shade = 0.55 * exp(-max(sd, 0.0) / 0.9) * (1.0 - coreA);
            float ca = min(coreA + shade, 1.0) * in.alpha;
            return float4(cutCol * ca, ca);
        }
        float3 hue = in.color.rgb;
        // ink 0: luminous pixels for dark backdrops; ink 1: deep, saturated pixels for light backdrops.
        float3 lightCore = mix(float3(1.0, 0.975, 0.94), hue, 0.32);
        float3 darkCore = hue * 0.58;
        float3 coreCol = mix(lightCore, darkCore, in.ink);
        float3 rimCol = mix(coreCol * 0.55, hue * 0.32, in.ink);
        coreCol = mix(coreCol, rimCol, rim * 0.55);
        coreCol = mix(coreCol, float3(1.0), clamp(boost, 0.0, 1.0) * mix(0.45, 0.25, in.ink));
        float dist = max(sd, 0.0);
        float glowGain = mix(1.0, 0.55, in.ink) * (1.0 + boost);
        float glowA = (0.42 * exp(-dist / max(in.glow * 0.32, 0.3)) + 0.12 * exp(-dist / max(in.glow * 0.9, 0.3)))
                      * (1.0 - coreA) * glowGain;
        glowA = min(glowA, 0.9);
        // fade the glow out before the quad's edge so moving / rotated pixels never show a square outline
        float2 edge = abs(in.local) / float2(in.halfAlong + in.glow, in.halfPerp + in.glow);
        glowA *= 1.0 - smoothstep(0.6, 1.0, max(edge.x, edge.y));
        float3 col = coreCol * coreA + hue * glowA;
        float a = (coreA + glowA) * in.alpha;
        return float4(col * in.alpha, a);
    }
    """
}
