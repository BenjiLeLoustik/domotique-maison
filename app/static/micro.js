// Découpe le son du micro : n'envoie que les moments où quelqu'un parle.
// Le seuil suit le bruit de la pièce, si bien qu'une voix calme et éloignée suffit à le dépasser.
const FRAME = 320, BEFORE = 50, PAUSE = 35, LONGEST = 500, OVERLAP = 75;  // en trames de 20 ms
class Micro extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Float32Array(FRAME);
    this.filled = this.x = this.y = this.ticks = 0;
    this.floor = 1e-9;
    this.past = [];
    this.reset();
    this.port.onmessage = () => this.reset();
  }
  reset() { this.kept = []; this.recent = []; this.speech = false; this.loud = this.quiet = 0; }
  process([[input]]) {
    if (input) for (const v of input) {
      this.frame[this.filled++] = v;
      if (this.filled === FRAME) { this.take(this.frame); this.frame = new Float32Array(FRAME); this.filled = 0; }
    }
    return true;
  }
  take(frame) {
    let energy = 1e-12;
    for (const v of frame) {  // sans les graves : ventilation, frigo, circulation
      this.y = .9 * (this.y + v - this.x);
      this.x = v;
      energy += this.y * this.y / FRAME;
    }
    // Bruit de fond : le niveau des instants les plus calmes des 5 dernières secondes.
    this.past.push(energy);
    if (this.past.length > 250) this.past.shift();
    if (this.ticks % 5 === 0) this.floor = Math.max(1e-9, [...this.past].sort((a, b) => a - b)[Math.floor(this.past.length / 10)]);
    const ratio = energy / this.floor, loud = ratio > 2.5;
    if (++this.ticks % 5 === 0) this.port.postMessage({ level: 10 * Math.log10(Math.max(1, ratio)), speech: this.speech });
    this.kept.push(frame);
    if (!this.speech) {
      this.recent.push(loud);
      if (this.recent.length > 10) this.recent.shift();
      if (this.kept.length > BEFORE) this.kept.shift();
      if (this.recent.filter(Boolean).length >= 5) { this.speech = true; this.loud = 5; this.quiet = 0; }
      return;
    }
    if (loud) this.loud++;
    this.quiet = ratio < 2 ? this.quiet + 1 : 0;
    if (this.quiet >= PAUSE) { this.send(); this.reset(); }
    else if (this.kept.length >= LONGEST) { this.send(); this.kept = this.kept.slice(-OVERLAP); this.loud = 0; }
  }
  send() {
    if (this.loud < 12) return;  // un choc, une porte : pas une voix
    let peak = 1e-6;
    for (const f of this.kept) for (const v of f) peak = Math.max(peak, Math.abs(v));
    const sound = new Int16Array(this.kept.length * FRAME);
    this.kept.forEach((f, i) => f.forEach((v, j) => { sound[i * FRAME + j] = v / peak * 29000; }));
    this.port.postMessage({ sound: sound.buffer, seconds: sound.length / 16000 }, [sound.buffer]);
  }
}
registerProcessor("micro", Micro);
