function section(beats) {
  let end = 0;
  const cues = beats.map(([cel, duration]) => {
    if (!Number.isInteger(cel) || !(duration > 0)) throw Error("动作节拍无效");
    const start = end;
    end += duration;
    return {cel, start, end, duration};
  });
  return {cues, duration: end};
}

export function compileScores(raw) {
  return Object.fromEntries(Object.entries(raw).map(([name, value]) => {
    const entrance = section(value.enter);
    if (value.hold !== undefined) {
      if (!Number.isInteger(value.hold) || value.hold < 1 || value.loops)
        throw Error("保持表情的原画设置无效");
      return [name, {art:value.art ?? name, entrance, hold:value.hold}];
    }
    const tail = section(value.loops.flat());
    if (!tail.duration) throw Error("循环动作缺少节拍");
    return [name, {art:value.art ?? name, entrance, tail}];
  }));
}

function dissolve(first, last, amount) {
  const mixed = new Map();
  for (const [cel, weight] of first) mixed.set(cel, weight * (1 - amount));
  for (const [cel, weight] of last) mixed.set(cel, (mixed.get(cel) || 0) + weight * amount);
  return Array.from(mixed).filter(([,weight]) => weight > 0);
}

export function sampleDrawing(score, age) {
  const {entrance, tail} = score;
  let time = Math.max(0, age), phrase = entrance;
  if (time >= entrance.duration) {
    if (score.hold !== undefined) return [[score.hold, 1]];
    time = (time-entrance.duration) % tail.duration;
    phrase = tail;
  }
  const cue = phrase.cues.find(c => time<c.end) ?? phrase.cues.at(-1);
  return [[cue.cel,1]];
}

export class Acting {
  constructor(scores, now) {
    this.scores = scores;
    this.active = "idle";
    this.firstIdle = true;
    this.since = now;
    this.frozen = Object.fromEntries(Object.keys(scores).map(k => [k, sampleDrawing(scores[k], 0)]));
    this.entry = null;
  }
  current(now) {
    const sample = sampleDrawing(this.scores[this.active], now - this.since);
    if (!this.entry) return sample;
    const t = Math.min(1, Math.max(0, (now - this.entry.time)/.14));
    return t < 1 ? dissolve(this.entry.ink, sample, t*t*(3-2*t)) : sample;
  }
  syncIdle(now, age, allowGreeting) {
    if (this.active !== "idle" || !Number.isFinite(age)) return;
    if (allowGreeting === false) this.firstIdle = false;
    const intro = this.scores.idle.entrance.duration;
    const elapsed = Math.max(0, now - this.since);
    const sourceTime = Math.max(0, age) + (this.firstIdle ? 0 : intro);
    // Reconnecting or changing the feed must never replay a mouth pose already passed.
    this.since = now - Math.max(sourceTime, Math.min(elapsed, intro));
  }
  set(name, now, age, stillVisible) {
    if (name === this.active) return;
    this.frozen[this.active] = this.current(now);
    if (this.active === "idle") this.firstIdle = false;
    this.entry = stillVisible ? {ink:this.frozen[name],time:now} : null;
    this.active = name;
    this.since = now - Math.max(0, Number.isFinite(age) ? age : 0);
    if (name === "idle") this.since -= this.scores.idle.entrance.duration;
  }
  frames(now) {
    return {...this.frozen, [this.active]:this.current(now)};
  }
}
