// Share the base model's native shoulder/neck deformation across registered drawings.
export function referencePoints(rig) {
  const byState = {};
  let offset = rig.meshes.length;
  for (const mesh of rig.meshes) {
    const [kind, name] = mesh.name.split("_");
    if (kind !== "EyePaint") {
      const points = byState[name] ||= [];
      for (let i = 0; i < mesh.rest.length; i += 2)
        points.push({x:mesh.rest[i], y:mesh.rest[i+1], offset:offset+i});
    }
    offset += mesh.rest.length;
  }
  return {byState, length:offset};
}

function refine(mesh) {
  const rest = [...mesh.rest], uv = [...mesh.uv];
  let indices = [...mesh.indices];
  // The Editor may export a rectangular mesh with only two triangles. Subdivide
  // its original UV mapping so the head can move without pulling the waist.
  let longest = 0;
  for (let i=0; i<indices.length; i+=3) {
    for (let k=0; k<3; k++) {
      const a=2*indices[i+k], b=2*indices[i+(k+1)%3];
      longest=Math.max(longest, Math.hypot(rest[a]-rest[b],rest[a+1]-rest[b+1]));
    }
  }
  while (longest > .083) {
    const midpoints = new Map(), next=[];
    function midpoint(a,b) {
      const key=Math.min(a,b)*65536+Math.max(a,b);
      if (midpoints.has(key)) return midpoints.get(key);
      const n=rest.length/2;
      rest.push((rest[2*a]+rest[2*b])/2,(rest[2*a+1]+rest[2*b+1])/2);
      uv.push((uv[2*a]+uv[2*b])/2,(uv[2*a+1]+uv[2*b+1])/2);
      midpoints.set(key,n);
      return n;
    }
    for (let i=0;i<indices.length;i+=3) {
      const a=indices[i],b=indices[i+1],c=indices[i+2];
      const ab=midpoint(a,b),bc=midpoint(b,c),ca=midpoint(c,a);
      next.push(a,ab,ca, ab,b,bc, ca,bc,c, ab,bc,ca);
    }
    indices=next;longest/=2;
  }
  return {rest:new Float32Array(rest),uv:new Float32Array(uv),indices:new Uint16Array(indices)};
}

export function bindDrawing(mesh, points) {
  const {rest,uv,indices} = refine(mesh);
  const offsets=new Uint32Array(rest.length*2),weights=new Float32Array(offsets.length);
  const origin=new Float32Array(rest.length),posed=new Float32Array(rest.length);
  for(let i=0;i<rest.length;i+=2) {
    const pairs=points.map(p=>({p,d:(p.x-rest[i])**2+(p.y-rest[i+1])**2}));
    pairs.sort((a,b)=>a.d-b.d);
    let total=0;
    for(let k=0;k<4;k++) total+=1/(pairs[k].d+.00009);
    for(let k=0;k<4;k++) {
      const {p,d}=pairs[k],weight=1/((d+.00009)*total);
      offsets[2*i+k]=p.offset;weights[2*i+k]=weight;
      origin[i]+=p.x*weight;origin[i+1]+=p.y*weight;
    }
  }
  function deform(native) {
    for(let i=0;i<rest.length;i+=2) {
      let x=rest[i]-origin[i],y=rest[i+1]-origin[i+1];
      for(let k=0;k<4;k++) {
        const j=2*i+k,at=offsets[j],w=weights[j];
        x+=native[at]*w;y+=native[at+1]*w;
      }
      posed[i]=x;posed[i+1]=y;
    }
    return posed;
  }
  return {rest,uv,indices,deform};
}
