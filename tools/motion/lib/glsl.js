// GLSL 共享库：噪声 / SDF / 色彩科学。所有函数确定性，只吃传进来的时间。
window.GLSL = {};

window.GLSL.common = `
// ---------- 哈希与噪声 ----------
// 迭代式 hash：比 fract(sin) 稳定，不会在大坐标上出条带
float hash11(float p){ p = fract(p * 0.1031); p *= p + 33.33; p *= p + p; return fract(p); }
float hash12(vec2 p){ vec3 p3 = fract(vec3(p.xyx) * 0.1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
float hash13(vec3 p3){ p3 = fract(p3 * 0.1031); p3 += dot(p3, p3.zyx + 31.32); return fract((p3.x + p3.y) * p3.z); }

vec3 hash33(vec3 p3){
  p3 = fract(p3 * vec3(0.1031, 0.1030, 0.0973));
  p3 += dot(p3, p3.yxz + 33.33);
  return fract((p3.xxy + p3.yxx) * p3.zyx);
}

float noise3(vec3 x){
  vec3 i = floor(x), f = fract(x);
  f = f * f * (3.0 - 2.0 * f);
  float n000 = hash13(i + vec3(0,0,0)), n100 = hash13(i + vec3(1,0,0));
  float n010 = hash13(i + vec3(0,1,0)), n110 = hash13(i + vec3(1,1,0));
  float n001 = hash13(i + vec3(0,0,1)), n101 = hash13(i + vec3(1,0,1));
  float n011 = hash13(i + vec3(0,1,1)), n111 = hash13(i + vec3(1,1,1));
  return mix(mix(mix(n000, n100, f.x), mix(n010, n110, f.x), f.y),
             mix(mix(n001, n101, f.x), mix(n011, n111, f.x), f.y), f.z);
}

// 值域 [-1,1]，用于置换和位移，避免全局正向偏移
float snoise3(vec3 x){ return noise3(x) * 2.0 - 1.0; }

const mat3 ROT = mat3(0.00, 0.80, 0.60,
                     -0.80, 0.36, -0.48,
                     -0.60, -0.48, 0.64);

float fbm3(vec3 p, int oct){
  float a = 0.5, s = 0.0, norm = 0.0;
  for (int i = 0; i < 8; i++){
    if (i >= oct) break;
    s += a * noise3(p);
    norm += a;
    p = ROT * p * 2.02;
    a *= 0.5;
  }
  return s / max(norm, 1e-5);
}

// 域扭曲：做出烟雾 / 星云的丝缕感，关键是让位移量也受噪声调制
float warpedFbm(vec3 p, int oct, float w){
  vec3 q = vec3(fbm3(p + vec3(0.0, 0.0, 0.0), oct),
                fbm3(p + vec3(5.2, 1.3, 2.8), oct),
                fbm3(p + vec3(1.7, 9.2, 4.1), oct));
  return fbm3(p + w * (q * 2.0 - 1.0), oct);
}

// ---------- 几何 ----------
mat2 rot2(float a){ float c = cos(a), s = sin(a); return mat2(c, -s, s, c); }

float smin(float a, float b, float k){
  float h = clamp(0.5 + 0.5 * (b - a) / k, 0.0, 1.0);
  return mix(b, a, h) - k * h * (1.0 - h);
}
float smax(float a, float b, float k){ return -smin(-a, -b, k); }

float sdSphere(vec3 p, float r){ return length(p) - r; }
float sdBox(vec3 p, vec3 b){
  vec3 q = abs(p) - b;
  return length(max(q, 0.0)) + min(max(q.x, max(q.y, q.z)), 0.0);
}
float sdTorus(vec3 p, vec2 t){
  vec2 q = vec2(length(p.xz) - t.x, p.y);
  return length(q) - t.y;
}
float sdCapsule(vec3 p, vec3 a, vec3 b, float r){
  vec3 pa = p - a, ba = b - a;
  float h = clamp(dot(pa, ba) / dot(ba, ba), 0.0, 1.0);
  return length(pa - ba * h) - r;
}
// 圆角并集，给硬表面加"被热熔过"的有机边缘
float opRound(float d, float r){ return d - r; }
`;

window.GLSL.camera = `
// 相机：位置 / 目标 / 焦距，一次算好射线方向
vec3 rayDir(vec2 uv, vec3 ro, vec3 ta, float fov){
  vec3 fw = normalize(ta - ro);
  vec3 rt = normalize(cross(vec3(0.0, 1.0, 0.0), fw));
  vec3 up = cross(fw, rt);
  return normalize(uv.x * rt + uv.y * up + fov * fw);
}
// 电影镜头偏好：轻微桶形畸变，边缘有"广角感"而不是数学上的笔直
vec2 lensDistort(vec2 uv, float k){
  float r2 = dot(uv, uv);
  return uv * (1.0 + k * r2);
}
`;

window.GLSL.color = `
// sRGB <-> 线性。所有光照计算都在线性空间做，最后一步才回 sRGB
vec3 srgbToLinear(vec3 c){
  return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c));
}
vec3 linearToSrgb(vec3 c){
  c = max(c, 0.0);
  return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c));
}

// ACES filmic 近似（Narkowicz）。高光滚降平滑，不出硬切白块
vec3 aces(vec3 x){
  const float a = 2.51, b = 0.03, c = 2.43, d = 0.59, e = 0.14;
  return clamp((x * (a * x + b)) / (x * (c * x + d) + e), 0.0, 1.0);
}

// 色温近似：T 在 1500~15000K，返回线性 RGB 权重
vec3 kelvin(float k){
  k = clamp(k, 1000.0, 15000.0) / 100.0;
  float r, g, b;
  r = (k <= 66.0) ? 1.0 : clamp(1.292936186 * pow(k - 60.0, -0.1332047592), 0.0, 1.0);
  g = (k <= 66.0) ? clamp(0.3900815787 * log(k) - 0.6318414437, 0.0, 1.0)
                  : clamp(1.129890861 * pow(k - 60.0, -0.0755148492), 0.0, 1.0);
  b = (k >= 66.0) ? 1.0 : (k <= 19.0 ? 0.0 : clamp(0.5432067891 * log(k - 10.0) - 1.196254089, 0.0, 1.0));
  return vec3(r, g, b);
}

// 胶片颗粒：亮度越低颗粒越明显（真实底片的颗粒分布）
float grain(vec2 px, float t, float amt){
  float n = hash12(px + fract(t) * 137.0) + hash12(px * 1.37 + fract(t) * 71.0) - 1.0;
  return n * amt;
}
`;

// 全屏三角形的顶点着色器：不用顶点缓冲，按 gl_VertexID 直接生成
window.GLSL.fullscreenVS = `#version 300 es
out vec2 vUv;
void main(){
  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
  vUv = p;
  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}`;
