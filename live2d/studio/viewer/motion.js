import {Acting} from "./acting.js";

export const labels = {idle:"待机",think:"思考",library:"查知识库",plan:"找策略",ready:"拿牌",play:"出牌",ask:"询问 GPT",sl:"正在撬动 SL 按钮",win:"通关",stunned:"呆住"};
export const sequence = Object.keys(labels).filter(s=>s!=="win").concat("win");
const FADE_SECONDS = .16;

export class Choreography {
  constructor(time,scores) {
    this.acting = new Acting(scores,time);
    this.logical = "idle";
    this.start = time;
    this.source = sequence.map(name => Number(name==="idle"));
  }

  weights(time) {
    const u = Math.min(1,Math.max(0,(time-this.start)/FADE_SECONDS));
    const blend = u*u*(3-2*u);
    return this.source.map((value,i) => value*(1-blend) + Number(sequence[i]===this.logical)*blend);
  }

  set(state,time,age=0) {
    if (!Object.hasOwn(labels,state) || state===this.logical) return;
    this.source = this.weights(time);
    this.acting.set(state,time,age,this.source[sequence.indexOf(state)]>0);
    this.start = time;
    this.logical = state;
  }

  advance(time) {
    // Shared phase lets a small lift continue through a cut or an interrupted fade.
    const breath = .5-.5*Math.cos(time*1.50);
    const follow = .5-.5*Math.cos(time*1.50-.32);
    return {pose:this.logical,weights:this.weights(time),drawings:this.acting.frames(time),breath,follow};
  }
}
