cbuffer Camera : register(b0)
{
    float4 viewer; // metres: right, down, distance from glass, physical screen width
    float2 crop;
};

struct Vertex { float4 position : SV_Position; float2 uv : TEXCOORD0; };
Vertex VS(uint id : SV_VertexID)
{
    Vertex v;
    v.uv = float2((id << 1) & 2, id & 2);
    v.position = float4(v.uv * float2(2,-2) + float2(-1,1), 0, 1);
    return v;
}

float hash(int2 p)
{
    uint h = asuint(p.x) * 0x9e3779b9u + asuint(p.y) * 0x85ebca6bu;
    h ^= h >> 16;
    h *= 0x7feb352du;
    h ^= h >> 15;
    return (h >> 8) / 16777216.0;
}

float noise(float2 p)
{
    int2 i = int2(floor(p));
    float2 f = frac(p);
    f = f*f*(3-2*f);
    return lerp(lerp(hash(i), hash(i+int2(1,0)), f.x),
                lerp(hash(i+int2(0,1)), hash(i+1), f.x), f.y);
}

float stone(float2 p)
{
    return .53*noise(p) + .29*noise(p*2.07+19) + .18*noise(p*4.17);
}

float3 landscape(float2 ray)
{
    float sun = length(ray-float2(.128,.110));
    float3 sky = lerp(float3(187,172,148), float3(53,92,102), saturate(ray.y*1.95));
    sky += (stone(ray*float2(6,20))-.5)*17 + exp(-sun*5.8)*float3(54,32,13);
    sky = lerp(sky, float3(255,228,164), saturate((.036-sun)*4500));
    const float4 levels = float4(.055,.033,.005,-.023);
    const float4 amplitudes = float4(.18,.135,.091,.055);
    const float3 colors[4] = {float3(146,151,140),float3(111,132,127),float3(78,109,110),float3(60,89,90)};
    if (ray.y < .18)
    {
        [unroll] for (int k=3; k>=0; --k)
        {
            float ridge = levels[k] + amplitudes[k]*(stone(float2(ray.x*5.6+k*11,k*9))-.46)
                        + .017*sin(ray.x*16+k*2);
            if (ray.y < ridge)
                return colors[k] + (stone(float2(ray.x*68+k*6,ray.y*26+ray.x*15))-.42)*20;
        }
    }
    return sky;
}

// Each arch is a finite annular cylinder. Find its first solid point within
// the slab, including rays that enter through the opening or the outer wall.
static const float4 arches[4] = {
    float4(5.5,4.15,.75,1.10), float4(10,4.28,.66,1.03),
    float4(15.9,4.48,.60,.95), float4(23.6,4.64,.50,.85)
};
static const float4 centers = float4(-.34,0,.30,.52);

float3 trace(float3 eye, float2 ray, float limit, out bool hit)
{
    hit = false;
    float a = max(dot(ray,ray), 1e-12);
    [loop] for (int i=0; i<4; ++i)
    {
        float4 ring = arches[i];
        float front = ring.x-eye.z, back = front+ring.w;
        if (back <= 0 || front > limit) continue;
        float2 origin = eye.xy-float2(centers[i],.32);
        float b = dot(origin,ray);
        float closest = -b/a;
        float2 radial = origin+ray*closest;
        float radialSq = dot(radial,radial);
        float outer = ring.y+ring.z;
        if (radialSq > outer*outer) continue;
        float halfOuter = sqrt((outer*outer-radialSq)/a);
        float t = max(max(0,front), closest-halfOuter);
        float end = min(min(back,limit), closest+halfOuter);
        if (t > end) continue;
        float2 p = origin + t*ray;
        if (dot(p,p) < ring.y*ring.y)
        {
            t = closest + sqrt(max(0,ring.y*ring.y-radialSq)/a);
            if (t > end) continue;
            p = origin+t*ray;
        }
        float radius = length(p);
        float angle = atan2(p.y,p.x);
        float z = t-front;
        bool side = z > .0001 && z < ring.w-.0001;
        float u = angle*ring.y, v = side ? z : radius-ring.y;
        float grain = noise(float2(u,v)*160)-.5;
        float mottling = stone(float2(u*1.7+i*217,v*2.1))-.5;
        float normalLight = dot(float2(-.66,.53),p)/radius;
        if (radius < ring.y+ring.z*.5) normalLight = -normalLight;
        float3 base = lerp(float3(27,43,46),float3(93,109,106),saturate((side?normalLight:-.14)*.6+.5));
        float joint = abs(frac(angle*5.092958+i*.28+.5)-.5);
        base += mottling*35+grain*8;
        base *= (1-.38*saturate((.016-joint)*69))*(.83+.22*saturate(.5+.5*p.y/ring.y));
        if (i==0) base *= .82;
        float lip = side ? min(z,ring.w-z) : min(v,ring.z-v);
        base += saturate(1-abs(lip)/.043)*float3(21,22,18);
        float band = side ? min(abs(z-.15),abs(z-ring.w+.13)) : min(abs(v-.085),abs(v-ring.z+.1));
        float3 bronze = lerp(float3(106,70,43),float3(200,159,98),saturate(.52+.38*sin(angle*2.2+.5)+mottling*.5));
        base = lerp(base,bronze+grain*12,saturate((.021-band)*400));
        hit = true;
        return lerp(float3(145,157,149),base,exp(-.014*(ring.x-3)));
    }
    return limit < 100000 ? 0 : landscape(ray);
}

float4 PS(Vertex v) : SV_Target
{
    // Project through a fixed point on the physical screen for every texel.
    // The neutral eye reproduces the composition of the original Tide Vault.
    float2 uv = (v.uv-.5)*crop;
    const float2 centerRay = float2(-.105,.042);
    const float screenZ = 2.3;
    const float3 neutralEye = float3(-1.10,1.52,0);
    float2 translation = viewer.xy*float2(1,-1)*screenZ*1.68*crop.x/max(viewer.w,.1);
    // Dolly along the framed center line. Advancing along world Z would
    // steer the off-center composition vertically and horizontally.
    float dolly = (.83-clamp(viewer.z,.5,1.2))*screenZ/.83;
    float3 eye = neutralEye+float3(translation+centerRay*dolly,dolly);
    eye.y = max(.10,eye.y);
    float2 screenPoint = neutralEye.xy+screenZ*(centerRay+uv*float2(1.68,-.945));
    float2 ray = (screenPoint-eye.xy)/(screenZ-eye.z);
    float water = ray.y < -.00001 ? min(100000,-eye.y/ray.y) : 100000;
    bool hit;
    float3 color = trace(eye,ray,water,hit);
    if (!hit && water < 100000)
    {
        float3 surface = eye + water*float3(ray,1);
        float x = surface.x, z = surface.z;
        float attenuation = 1/(1+(z/53)*(z/53));
        float phase = z*7+2.9*sin(x*1.7+z*.77)+noise(surface.xz*float2(1,.8))*4.8;
        float ripple = sin(phase)+.46*sin(z*19+x*2.4+2*sin(x*3.7+z*1.8));
        float2 reflected = ray*float2(1,-1) + attenuation*float2(.005*sin(z*4.8+x*1.4)+.0035*sin(phase),.017*ripple);
        float3 reflection = trace(surface,reflected,100000,hit);
        color = lerp(float3(15,46,50),reflection,.43+.53*pow(1-saturate(-ray.y),5))+ripple*attenuation*2.2;
    }
    float2 vignette = uv-float2(.02,0);
    color *= 1-.125*saturate(dot(vignette*vignette,float2(1.8,.95)));
    return float4((color+hash(int2(v.position.xy))-.5)/255,1);
}
