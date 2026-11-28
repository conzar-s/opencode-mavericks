// diffcorpus.mjs -- differential corpus for the no-AVX simdutf shim.
//
// Runs every patched surface (patches 29-32) over deterministic pseudo-random and
// adversarial inputs, and prints an FNV-1a-64 hash of the whole result set. Two bun
// binaries that disagree anywhere -- for example a SIMD-dispatch build and a
// forced-scalar build -- produce different hashes, so the hash is the assertion.
//
//   ./bun-profile selftest/diffcorpus.mjs
//
// Reference hash for this corpus with the current patches: 7011811abb470a0d
// (236464 records, 18910874 bytes). Recompute it if a patch legitimately changes
// a result, and record the new value in results.txt.
const { transcode, isAscii, isUtf8 } = require("buffer");

// xorshift32 so the corpus is identical on every run and every machine.
let s = 0x9e3779b9;
function rnd() {
  s ^= s << 13; s >>>= 0;
  s ^= s >> 17;
  s ^= s << 5;  s >>>= 0;
  return s;
}
const hex = (u8) => Buffer.from(u8).toString("hex");

const out = [];
function rec(...parts) { out.push(parts.join("\t")); }

// ── string corpus ────────────────────────────────────────────────────────────
const alphabets = {
  ascii:    () => rnd() & 0x7f,
  latin1:   () => rnd() & 0xff,
  bmp:      () => { // arbitrary UTF-16 code unit, surrogates included
    const hi = [0x0000, 0x007f, 0x0080, 0x07ff, 0x0800, 0xd7ff, 0xe000, 0xfffd][rnd() % 8];
    const lo = [0x0000, 0x0041, 0x007f, 0x0080, 0x0800, 0xdbff, 0xdc00, 0xe000, 0xfffd, 0xffff][rnd() % 10];
    return hi === 0xd7ff || hi === 0xe000 ? lo : ((hi << 16) | lo) & 0xffff;
  },
  astral:   () => { // surrogate pairs that form valid astral code points
    const hi = 0xd800 + (rnd() % 0x400);
    const lo = 0xdc00 + (rnd() % 0x400);
    return ((hi << 16) | lo) & 0xffff;
  },
  utf8ish:  () => { // bytes that are mostly-valid UTF-8 with corruption
    const t = rnd() % 6;
    if (t === 0) return 0x41;
    if (t === 1) return 0xc3 | (rnd() & 0x1f);         // 2-byte lead
    if (t === 2) return 0x80 | (rnd() & 0x3f);         // continuation
    if (t === 3) return 0xe2 | (rnd() & 0x0f);         // 3-byte lead
    if (t === 4) return 0xf0 | (rnd() & 0x07);         // 4-byte lead
    return rnd() & 0xff;                               // arbitrary
  },
};

const N = 1500;
for (const [aname, gen] of Object.entries(alphabets)) {
  for (let i = 0; i < N; i++) {
    const len = rnd() % 40;                      // includes len 0
    const units = Array.from({ length: len }, gen);
    const u16 = Uint16Array.from(units);
    let str, u8, l1;
    try { str = Buffer.from(u16).toString("utf16le"); } catch { str = null; }
    try { u8 = Buffer.from(str, "utf8"); } catch { u8 = null; }
    try { l1 = Buffer.from(u8).toString("latin1"); } catch { l1 = null; }

    rec(aname, i, "u16hex", hex(u16));
    rec(aname, i, "u8hex",  hex(u8));
    rec(aname, i, "l1hex",  hex(Buffer.from(l1, "latin1")));
    rec(aname, i, "isAscii", String(isAscii(u8)));
    rec(aname, i, "isUtf8",  String(isUtf8(u8)));
    rec(aname, i, "len8",    String(u8.length));
    rec(aname, i, "len16",   String(Buffer.from(str, "utf16le").length));
    rec(aname, i, "wellformed", str.toWellFormed());
    rec(aname, i, "u8round", hex(Buffer.from(str, "utf8")));
    rec(aname, i, "u16round", hex(Buffer.from(u8, "utf16le")));
    rec(aname, i, "l1round", hex(Buffer.from(u8, "latin1")));
    rec(aname, i, "l1->u16", hex(Buffer.from(u8, "latin1").toString("utf16le") ? Buffer.from(l1, "latin1") : Buffer.alloc(0)));
    rec(aname, i, "b64", Buffer.from(u8).toString("base64"));
    rec(aname, i, "b64url", Buffer.from(u8).toString("base64url"));
    rec(aname, i, "b64b64", hex(Buffer.from(Buffer.from(u8).toString("base64"), "base64")));
    rec(aname, i, "b64urlb64url", hex(Buffer.from(Buffer.from(u8).toString("base64url"), "base64url")));
    rec(aname, i, "b64hex", hex(Buffer.from(Buffer.from(u8).toString("hex"), "hex")));
    rec(aname, i, "maxb64", String(Buffer.byteLength(Buffer.from(u8).toString("base64"))));
    rec(aname, i, "xcode", (() => { try { return encodeURIComponent(str); } catch (e) { return "E:" + e.name; } })());
    rec(aname, i, "unxcode", (() => { try { return decodeURIComponent(encodeURIComponent(str)); } catch (e) { return "E:" + e.name; } })());
    rec(aname, i, "tdec", (() => { try { return new TextDecoder().decode(u8); } catch { return "E"; } })());
    rec(aname, i, "tenc", hex(new TextEncoder().encode(str)));
    for (const enc of ["utf16le", "latin1", "ascii"]) {
      rec(aname, i, "tc." + enc, (() => {
        try { return hex(Buffer.from(transcode(u8, "utf8", enc))); } catch (e) { return "E:" + e.code; }
      })());
    }
    for (const enc of ["utf8", "utf16le", "latin1", "ascii"]) {
      rec(aname, i, "tc16." + enc, (() => {
        try { return hex(Buffer.from(transcode(u16, "utf16le", enc))); } catch (e) { return "E:" + e.code; }
      })());
    }
    rec(aname, i, "tc.latin1->u16", (() => {
      try { return hex(Buffer.from(transcode(Buffer.from(l1, "latin1"), "latin1", "utf16le"))); } catch (e) { return "E:" + e.code; }
    })());
  }
}

// ── base64 decoder corpus: padding, whitespace, invalid chars, urlsafe ───────
const b64chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/-_= \n\r\t!@#$%^&*()";
for (let i = 0; i < 2000; i++) {
  const len = rnd() % 24;
  let t = "";
  for (let k = 0; k < len; k++) t += b64chars[rnd() % b64chars.length];
  rec("b64", i, "raw", t.replace(/\n/g, "\\n").replace(/\r/g, "\\r").replace(/\t/g, "\\t"));
  for (const enc of ["base64", "base64url"]) {
    rec("b64", i, enc, (() => { try { return hex(Buffer.from(t, enc)); } catch (e) { return "E:" + (e.code ?? e.name); } })());
  }
  rec("b64", i, "atob", (() => { try { return hex(Buffer.from(atob(t), "binary")); } catch (e) { return "E:" + e.name; } })());
}

// ── btoa/atob round trip over latin1-representable strings ───────────────────
for (let i = 0; i < 500; i++) {
  const len = rnd() % 64;
  const b = Buffer.from(Array.from({ length: len }, () => rnd() & 0xff));
  const t = b.toString("latin1");
  rec("btoa", i, "hex", hex(Buffer.from(t, "latin1")));
  rec("btoa", i, "b64", btoa(t));
  rec("btoa", i, "round", (() => { try { return hex(Buffer.from(atob(btoa(t)), "binary")); } catch (e) { return "E:" + e.name; } })());
  rec("btoa", i, "matches", String(btoa(t) === b.toString("base64")));
}

// ── large payloads: exercise loop/vectorization boundaries ───────────────────
for (const n of [0, 1, 2, 3, 4, 7, 8, 15, 16, 31, 32, 63, 64, 65, 127, 128, 129,
                 255, 256, 257, 511, 512, 1000, 4095, 4096, 4097, 65535, 65536, 100000]) {
  const b = Buffer.alloc(n);
  for (let i = 0; i < n; i++) b[i] = rnd() & 0xff;
  const u = Buffer.alloc(n);
  for (let i = 0; i + 1 < n; i += 2) { const c = 0x20 + (rnd() % 0x2000); u.writeUInt16LE(c, i); }
  rec("big", n, "b64", Buffer.from(b).toString("base64"));
  rec("big", n, "b64url", Buffer.from(b).toString("base64url"));
  rec("big", n, "b64len", String(b.toString("base64").length));
  rec("big", n, "hex", b.toString("hex"));
  rec("big", n, "latin1", hex(Buffer.from(b.toString("latin1"), "latin1")));
  rec("big", n, "utf16", u.toString("utf16le"));
  rec("big", n, "u16->u8", hex(Buffer.from(u, "utf16le")));
  rec("big", n, "u16->l1", hex(Buffer.from(Buffer.from(u, "utf16le").toString("utf16le"), "utf16le")));
  rec("big", n, "wf", Buffer.from(u, "utf16le").toString("utf16le").toWellFormed());
  rec("big", n, "isAscii", String(isAscii(Buffer.from(b))));
  rec("big", n, "isUtf8", String(isUtf8(Buffer.from(b))));
  rec("big", n, "l1->u16", hex(Buffer.from(b.toString("latin1"), "latin1")));
  rec("big", n, "tc16", (() => { try { return hex(Buffer.from(transcode(u, "utf16le", "utf8"))); } catch (e) { return "E:" + e.code; } })());
  rec("big", n, "tc8", (() => { try { return hex(Buffer.from(transcode(b, "latin1", "utf16le"))); } catch (e) { return "E:" + e.code; } })());
  rec("big", n, "b64back", hex(Buffer.from(b.toString("base64"), "base64")));
  rec("big", n, "u16back", hex(Buffer.from(b.toString("latin1"), "latin1")));
}

// ── PEM/DER style base64 (NodeTLS.cpp path) ─────────────────────────────────
for (let i = 0; i < 200; i++) {
  const n = 32 + (rnd() % 400);
  const b = Buffer.alloc(n);
  for (let k = 0; k < n; k++) b[k] = rnd() & 0xff;
  rec("pem", i, "std", b.toString("base64"));
  rec("pem", i, "url", b.toString("base64url"));
  rec("pem", i, "rt", hex(Buffer.from(b.toString("base64"), "base64")));
  rec("pem", i, "rtu", hex(Buffer.from(b.toString("base64url"), "base64url")));
  rec("pem", i, "maxlen", String(Buffer.byteLength(b.toString("base64"))));
}

const text = out.join("\n");
console.log("records:", out.length, "bytes:", text.length);
// FNV-1a 64-bit over the whole corpus, printed in hex.
let h = 0xcbf29ce484222325n;
const buf = Buffer.from(text, "utf8");
for (let i = 0; i < buf.length; i++) { h ^= BigInt(buf[i]); h = (h * 0x100000001b3n) & 0xffffffffffffffffn; }
console.log("CORPUS_FNV1A64:", h.toString(16).padStart(16, "0"));
