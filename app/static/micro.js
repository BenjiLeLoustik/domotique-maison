// N'envoie que les moments où quelqu'un parle, par morceaux d'un quart de seconde : ils sont analysés au fil de l'eau.
// Le seuil suit le bruit de la pièce, si bien qu'une voix calme et éloignée suffit à le dépasser.
const FRAME = 320, BEFORE = 50, PAUSE = 30, CHUNK = 12;  // en trames de 20 ms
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
  reset() { this.kept = []; this.recent = []; this.speech = this.sent = false; this.loud = this.quiet = 0; }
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
    const end = this.quiet >= PAUSE;
    if (!this.sent && this.loud < 9) { if (end) this.reset(); return; }  // un choc, une porte : pas une voix
    if (end || !this.sent || this.kept.length >= CHUNK) this.send(end);
    if (end) this.reset();
  }
  send(end) {
    const sound = new Float32Array(this.kept.length * FRAME);
    this.kept.forEach((f, i) => sound.set(f, i * FRAME));
    this.kept = [];
    this.port.postMessage({ sound, start: !this.sent, end }, [sound.buffer]);
    this.sent = true;
  }
}
registerProcessor("micro", Micro);
