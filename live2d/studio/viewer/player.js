import {compileScores} from "./acting.js";
import {labels,sequence,Choreography} from "./motion.js";

export async function loadStage() {
  const json=async url=>{
    const res=await fetch(url);
    if(!res.ok)throw Error("无法读取 "+url);
    return res.json();
  };
  const loadPack=async name=>{
    const atlas=new Image();atlas.src="/"+name+".png";
    const [data]=await Promise.all([json("/"+name+".rig.json"),atlas.decode()]);
    return {...data,atlas};
  };
  const [study,react,raw]=await Promise.all([loadPack("Study"),loadPack("React"),json("/acting.json")]);
  return {packs:[study,react],scores:compileScores(raw)};
}

const vertex=`#version 300 es
in vec2 point; in vec2 coord;
uniform vec2 offset; out vec2 uv;
void main(){uv=coord;gl_Position=vec4(point+offset,0.,1.);}`;
const copyVertex=`#version 300 es
out vec2 uv;
void main(){vec2 pt=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2));uv=pt;gl_Position=vec4(pt*2.-1.,0.,1.);}`;
const frag=`#version 300 es
precision highp float;
uniform sampler2D atlas; uniform float opacity; in vec2 uv; out vec4 color;
void main(){color=texture(atlas,uv)*opacity;}`;

function program(gl,vs) {
  const prog=gl.createProgram();
  for(const [type,source] of [[gl.VERTEX_SHADER,vs],[gl.FRAGMENT_SHADER,frag]]) {
    const shader=gl.createShader(type);gl.shaderSource(shader,source);gl.compileShader(shader);
    if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(shader));
    gl.attachShader(prog,shader);
  }
  gl.linkProgram(prog);
  if(!gl.getProgramParameter(prog,gl.LINK_STATUS))throw Error(gl.getProgramInfoLog(prog));
  return prog;
}
function texture(gl) {
  const tex=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,tex);
  for(const k of [gl.TEXTURE_MIN_FILTER,gl.TEXTURE_MAG_FILTER])gl.texParameteri(gl.TEXTURE_2D,k,gl.LINEAR);
  for(const k of [gl.TEXTURE_WRAP_S,gl.TEXTURE_WRAP_T])gl.texParameteri(gl.TEXTURE_2D,k,gl.CLAMP_TO_EDGE);
  return tex;
}

const order=["Tuft","Drawing","Upper","Front","Key","Accent"];
// Units are source pixels on the 384-pixel model canvas. One translation
// applies to every vertex of a part, including its original texture coordinates.
export function partOffset(kind,state,breath,follow) {
  const lift=state==="stunned"?.65:1.65;
  // The raised rest pose aligns with the top edge of the occluding sleeves.
  // On exhale the upper artwork settles behind them, maintaining overlap.
  if(kind==="Upper")return [0,lift*breath];
  if(kind==="Tuft")return [.2*follow,lift*breath+.55*follow];
  if(kind==="Accent")return [0,-1.8*follow];
  return [0,0];
}

export class Renderer {
  constructor(canvas,{packs,scores}) {
    const gl=canvas.getContext("webgl2",{alpha:true,premultipliedAlpha:true,antialias:false,depth:false,preserveDrawingBuffer:true});
    if(!gl)throw Error("此浏览器没有启用 WebGL 2。");
    this.gl=gl;this.draw=program(gl,vertex);this.copy=program(gl,copyVertex);
    this.offset=gl.getUniformLocation(this.draw,"offset");
    this.opacity=gl.getUniformLocation(this.copy,"opacity");
    gl.useProgram(this.draw);gl.uniform1f(gl.getUniformLocation(this.draw,"opacity"),1);
    this.cels=new Map();
    this.scores=scores;
    for(const {atlas,meshes,size,origin,ppu} of packs) {
      const tex=texture(gl);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,true);gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,true);
      gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,atlas);
      for(const mesh of meshes) {
        const [,kind,group,num]=/^([A-Za-z]+)_([A-Za-z]+)(\d\d)$/.exec(mesh.name);
        const state=group.toLowerCase(),key=state+Number(num);
        if(!order.includes(kind))throw Error("未知部件 "+mesh.name);
        const vao=gl.createVertexArray();gl.bindVertexArray(vao);
        const attr=(name,data)=>{
          const buf=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,buf);
          gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(data),gl.STATIC_DRAW);
          const loc=gl.getAttribLocation(this.draw,name);gl.enableVertexAttribArray(loc);
          gl.vertexAttribPointer(loc,2,gl.FLOAT,false,0,0);
        };
        attr("point",mesh.rest.map((v,i)=>i%2 ? 1-2*(origin[1]-v*ppu)/size[1] : 2*(origin[0]+v*ppu)/size[0]-1));
        attr("coord",mesh.uv);
        const idx=gl.createBuffer();gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,idx);
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,new Uint16Array(mesh.indices),gl.STATIC_DRAW);
        if(!this.cels.has(key))this.cels.set(key,{tex,state,size,parts:[],landed:key==="plan8"});
        this.cels.get(key).parts.push({vao,kind,count:mesh.indices.length});
      }
    }
    for(const score of Object.values(scores)) {
      const ids=[...score.entrance.cues,...(score.tail?.cues || [])].map(c=>c.cel);
      if(score.hold!==undefined) ids.push(score.hold);
      for(const id of ids) if(!this.cels.has(score.art+id)) throw Error("缺少原画 "+score.art+id);
    }
    for(const cel of this.cels.values()) cel.parts.sort((a,b)=>order.indexOf(a.kind)-order.indexOf(b.kind));
    this.surface=texture(gl);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA8,canvas.width,canvas.height,0,gl.RGBA,gl.UNSIGNED_BYTE,null);
    this.fbo=gl.createFramebuffer();gl.bindFramebuffer(gl.FRAMEBUFFER,this.fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,this.surface,0);
    if(gl.checkFramebufferStatus(gl.FRAMEBUFFER)!==gl.FRAMEBUFFER_COMPLETE)throw Error("透明画布初始化失败");
    this.quad=gl.createVertexArray();gl.clearColor(0,0,0,0);
  }
  paintCel(cel,s) {
    const gl=this.gl;gl.useProgram(this.draw);gl.bindTexture(gl.TEXTURE_2D,cel.tex);
    gl.blendFunc(gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
    for(const {vao,kind,count} of cel.parts) {
      const [x,y]=cel.landed && kind==="Accent" ? [0,0] : partOffset(kind,cel.state,s.breath,s.follow);
      gl.uniform2f(this.offset,2*x/cel.size[0],-2*y/cel.size[1]);
      gl.bindVertexArray(vao);gl.drawElements(gl.TRIANGLES,count,gl.UNSIGNED_SHORT,0);
    }
  }
  paint(s) {
    const gl=this.gl;
    gl.bindFramebuffer(gl.FRAMEBUFFER,null);gl.clear(gl.COLOR_BUFFER_BIT);gl.enable(gl.BLEND);
    for(const [i,state] of sequence.entries())for(const [id,share] of s.drawings[state]) {
      const weight=s.weights[i]*share;if(weight<=0)continue;
      const slot=state==="idle" && (id===1 || id===6) ? (s.gazeCel || id) : id;
      const cel=this.cels.get(this.scores[state].art+slot);
      if(weight===1){this.paintCel(cel,s);return;}
      // Composite a whole pose first so hidden seams stay hidden during a fade.
      gl.bindFramebuffer(gl.FRAMEBUFFER,this.fbo);gl.clear(gl.COLOR_BUFFER_BIT);
      this.paintCel(cel,s);
      gl.bindFramebuffer(gl.FRAMEBUFFER,null);gl.blendFunc(gl.ONE,gl.ONE);
      gl.useProgram(this.copy);gl.uniform1f(this.opacity,weight);gl.bindTexture(gl.TEXTURE_2D,this.surface);
      gl.bindVertexArray(this.quad);gl.drawArrays(gl.TRIANGLES,0,3);
    }
  }
}

const qs=new URLSearchParams(location.search);
const overlay=qs.has("overlay");if(overlay)document.documentElement.classList.add("overlay");
const clock=()=>performance.now()/1000;
let actor;
const status=document.querySelector("#status"),mode=document.querySelector("#mode"),state=document.querySelector("#state");
const ports=["18757","18756"];let revision="",session=0,nextDemo=0,demo=0,offline=false;
const canvas=document.querySelector("canvas");
const stageElement=document.querySelector(".stage");
let bubble=document.createElement("img");
bubble.className="speech";bubble.hidden=true;stageElement.append(bubble);
function clearBubble(){
  bubble.hidden=true;bubble.removeAttribute("src");
  document.documentElement.classList.remove("speaking");
}
async function readBubble(packet){
  if(typeof packet.bubble!=="string" || !packet.bubble.startsWith("data:image/png;base64,"))return null;
  const image=new Image();
  image.className="speech";image.alt=labels[packet.pose]+"，求解器实时解说";image.src=packet.bubble;
  try{await image.decode();return image}catch{return null}
}
const buttons={};
function show(stateId,age=0){
  if(stateId!==actor.logical){gazeVersion++;gazeCel=0}
  actor.set(stateId,clock(),age);
  state.textContent=labels[stateId];
  for(const [k,b] of Object.entries(buttons))b.setAttribute("aria-pressed",String(k===stateId));
}
for(const k of sequence){
  const b=document.createElement("button");b.textContent=labels[k];b.onclick=()=>{if(!actor)return;mode.value="manual";changeMode();show(k)};buttons[k]=b;document.querySelector("#poses").append(b);
}
function changeMode(){
  session++;revision="";offline=false;nextDemo=clock()+3;demo=0;
  clearBubble();
  if(mode.value==="demo")show("idle");
  status.textContent=ports.includes(mode.value)?"正在连接本机状态源…":"";
  document.querySelector("#obs").href="/?overlay=1&port="+(ports.includes(mode.value)?mode.value:"18757");
  if(ports.includes(mode.value))poll(session,mode.value);
}
// Send only a direction from the local display. The game can keep focus.
const gazeSlots={left:7,right:8,up:9,down:10};
let gazeCel=0, gazeVersion=0;
async function watchPointer(){
  if(actor?.logical==="idle" && !document.hidden){
    const version=gazeVersion;
    try{
      const res=await fetch("/gaze",{signal:AbortSignal.timeout(900)});
      const direction=res.ok ? await res.json() : null;
      if(version===gazeVersion) gazeCel=gazeSlots[direction] || 0;
    }catch{gazeCel=0}
  }else gazeCel=0;
  setTimeout(watchPointer,110);
}
async function poll(active,port){
  while(active===session){
    try{
      const response=await fetch("/state?port="+port+"&after="+revision,{signal:AbortSignal.timeout(7500)});
      if(active!==session)return;
      if(response.status===204){status.textContent="已连接本机状态源";offline=false}
      else if(response.ok){
        const packet=await response.json();if(active!==session)return;
        const nextBubble=await readBubble(packet);if(active!==session)return;
        if(nextBubble){
          bubble.replaceWith(nextBubble);bubble=nextBubble;
          document.documentElement.classList.add("speaking");
        }else clearBubble();
        const firstPacket=revision==="";
        revision=String(packet.rev);offline=false;
        // Synchronize an already-running idle when first attaching to the solver.
        if(firstPacket && actor.logical==="idle" && packet.pose==="idle"){
          actor.acting.syncIdle(clock(),packet.age,packet.idleIntro);
        }
        if(actor.logical===packet.pose && packet.pose!=="idle" && Number.isFinite(packet.age)){
          actor.acting.since=clock()-Math.max(0,packet.age);
        }
        show(packet.pose,packet.age);status.textContent="已连接本机状态源";
      }else throw Error();
    }catch{
      if(active!==session)return;
      if(!offline){offline=true;revision="";clearBubble();show("idle")}
      status.textContent="等待状态源 · 在对应窗口开启录屏桌宠的 OBS 输出";
    }
    await new Promise(resolve=>setTimeout(resolve,offline?700:170));
  }
}
async function run(){
  const stage=await loadStage();
  actor=new Choreography(clock(),stage.scores);
  const renderer=new Renderer(canvas,stage);
  if(ports.includes(qs.get("port")))mode.value=qs.get("port");
  else if(overlay)mode.value="18757";
  mode.onchange=changeMode;show("idle");changeMode();
  watchPointer();
  let lastPaint=-Infinity;
  function tick(){
    const t=clock();
    if(t-lastPaint<1/36){requestAnimationFrame(tick);return;}
    lastPaint=t;
    if(mode.value==="demo" && t>=nextDemo){
      demo=(demo+1)%sequence.length;
      show(sequence[demo]);
      nextDemo=t+(["think","library","plan"].includes(sequence[demo])?7.4:5.2);
    }
    const s=actor.advance(t);
    s.gazeCel=gazeCel;
    renderer.paint(s);
    canvas.dataset.gaze=String(gazeCel);
    canvas.dataset.pose=s.pose;canvas.dataset.ready="true";
    canvas.dataset.cel=String(s.drawings[s.pose].reduce((a,b)=>a[1]>=b[1]?a:b)[0]);
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
}
run().catch(e=>{document.documentElement.classList.add("error");status.textContent="预览未能启动 · "+e.message;console.error(e)});
