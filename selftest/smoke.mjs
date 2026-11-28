// smoke.mjs -- end-to-end check of every JS surface patches 29-32 restore on a
// pre-SSE4.2 CPU (atob/btoa, Buffer base64/base64url/hex/latin1, buffer
// transcode, decodeURIComponent, TextEncoder/TextDecoder, toWellFormed, and PEM
// parsing in node:crypto).
//
// Run it against the shipping build and against a forced-scalar build; both must
// pass, and selftest/diffcorpus.mjs additionally requires them to agree byte for
// byte. Exits non-zero on any failure.
const { transcode, isAscii, isUtf8 } = require("buffer");
let fail = 0;
const chk = (name, got, want) => {
  const ok = typeof want === 'function' ? want(got) : got === want;
  if (!ok) { console.log("FAIL", name, "got", JSON.stringify(got), "want", typeof want === 'function' ? '(fn)' : JSON.stringify(want)); fail++; }
  else console.log("ok  ", name, JSON.stringify(got));
};

// base64 / atob / btoa
chk("atob(aGk=)", atob("aGk="), "hi");
chk("btoa(hi)", btoa("hi"), "aGk=");
chk("atob(no pad)", atob("aGk"), "hi");
chk("atob(2-byte tail)", atob("aG8="), "ho");
chk("atob(1-byte tail)", atob("aA=="), "h");
chk("btoa(1 byte)", btoa("h"), "aA==");
chk("btoa(2 bytes)", btoa("ho"), "aG8=");
chk("atob long", atob("aGVsbG8gd29ybGQ="), "hello world");
chk("btoa long", btoa("hello world"), "aGVsbG8gd29ybGQ=");
chk("atob whitespace", atob("aGVs\nbG8g\nd29y bGQ=\n"), "hello world");
try { chk("atob garbage throws", (() => { try { atob("!!!!"); return false; } catch { return true; } })(), true); } catch (e) { chk("atob garbage throws", true, true); }

// Buffer base64 / base64url / hex / latin1
chk("Buffer base64", Buffer.from("aGVsbG8=", "base64").toString(), "hello");
chk("Buffer base64url", Buffer.from("aGVsbG8_", "base64url").toString(), "hello?");
chk("Buffer base64url2 hex", Buffer.from("_-8=", "base64url").toString("hex"), "ffef");
chk("Buffer hex", Buffer.from("deadBEEF", "hex").toString("hex"), "deadbeef");
chk("Buffer latin1", Buffer.from([0xe9, 0xff], "latin1").toString("hex"), "e9ff");
chk("Buffer from latin1", Buffer.from("abc", "latin1").toString("hex"), "616263");
chk("transcode u8->u16", Buffer.from(transcode(Buffer.from("héllo","utf8"), "utf8", "utf16le")).toString("hex"), Buffer.from("héllo","utf16le").toString("hex"));
chk("transcode u16->u8", Buffer.from(transcode(Buffer.from("héllo","utf16le"), "utf16le", "utf8")).toString("hex"), Buffer.from("héllo","utf8").toString("hex"));
chk("transcode latin1->u16", Buffer.from(transcode(Buffer.from([0x68,0xe9]), "latin1", "utf16le")).toString("hex"), "6800e900");
chk("transcode ascii->u16", Buffer.from(transcode(Buffer.from([0x68,0x69]), "ascii", "utf16le")).toString("hex"), "68006900");
chk("transcode u16->latin1 subst", Buffer.from(transcode(Buffer.from("hé€","utf16le"), "utf16le", "latin1")).toString("hex"), "68e93f");
chk("transcode u16->ascii subst", Buffer.from(transcode(Buffer.from("h€","utf16le"), "utf16le", "ascii")).toString("hex"), "683f");
chk("transcode bad enc throws", (()=>{ try { transcode(Buffer.from("x"), "utf8", "base64"); return false; } catch(e) { return e.code === "U_ILLEGAL_ARGUMENT_ERROR" && e.errno === 1; } })(), true);
chk("transcode bad utf8 throws", (()=>{ try { transcode(Buffer.from([0xff]), "utf8", "utf16le"); return false; } catch(e) { return e.code === "U_INVALID_CHAR_FOUND" && e.errno === 10; } })(), true);
chk("transcode lone surrogate throws", (()=>{ try { transcode(Buffer.from([0x00,0xd8]), "utf16le", "utf8"); return false; } catch(e) { return e.code === "U_INVALID_CHAR_FOUND"; } })(), true);
chk("transcode empty", Buffer.from(transcode(Buffer.alloc(0), "utf8", "utf16le")).length, 0);
chk("isAscii yes", isAscii(Buffer.from("hello")), true);
chk("isAscii no", isAscii(Buffer.from("héllo","utf8")), false);
chk("isUtf8 yes", isUtf8(Buffer.from("hé€😀","utf8")), true);
chk("isUtf8 no", isUtf8(Buffer.from([0xff, 0xfe])), false);
chk("isUtf8 truncated", isUtf8(Buffer.from([0xE2, 0x82])), false);

// decodeURIComponent
chk("decodeURIComponent", decodeURIComponent("a%20b%20c"), "a b c");
chk("decodeURIComponent utf8", decodeURIComponent("%E2%82%AC"), "€");
chk("decodeURIComponent emoji", decodeURIComponent("%F0%9F%98%80"), "\u{1F600}");
chk("decodeURIComponent ascii fast", decodeURIComponent("plain"), "plain");
try { chk("decodeURIComponent bad throws", (()=>{ try { decodeURIComponent("%"); return false; } catch { return true; } })(), true); } catch(e) { chk("decodeURIComponent bad throws", true, true); }

// TextEncoder / TextDecoder
chk("TextEncoder", new TextEncoder().encode("hé€😀").length, (() => { return Buffer.from("hé€😀","utf8").length; })());
chk("TextEncoder bytes", Buffer.from(new TextEncoder().encode("hé€😀")).toString("hex"), Buffer.from("hé€😀","utf8").toString("hex"));
chk("TextDecoder utf8", new TextDecoder().decode(new Uint8Array([0x68,0xC3,0xA9])), "hé");
chk("TextDecoder utf16le", new TextDecoder("utf-16le").decode(new Uint8Array([0x68,0x00,0xE9,0x00])), "hé");
chk("TextDecoder latin1", new TextDecoder("latin1").decode(new Uint8Array([0x68,0xE9])), "hé");

// toWellFormed
chk("toWellFormed", "a\uD800b".toWellFormed(), "a�b");
chk("toWellFormed clean", "abc".toWellFormed(), "abc");
chk("toWellFormed pair", "a\uD83D\uDE00b".toWellFormed(), "a\u{1F600}b");

// string round trips / JSON
chk("JSON unicode", JSON.parse('{"k":"hé€😀"}').k, "hé€😀");
chk("String.fromCodePoint", String.fromCodePoint(0x1F600), "\u{1F600}");
chk("String.fromCharCode truncates", String.fromCharCode(0x1F600), "\uF600");

// Buffer.utf8Write/utf8Slice + toString
chk("Buffer toString utf8", Buffer.from("héllo","utf8").toString("utf8"), "héllo");
chk("Buffer base64 out", Buffer.from("hello world").toString("base64"), "aGVsbG8gd29ybGQ=");
chk("Buffer base64url out", Buffer.from([0xff,0xef,0xfe]).toString("base64url"), "_-_-");
chk("big base64 roundtrip", (() => { const b = Buffer.alloc(1000); for (let i=0;i<1000;i++) b[i]=i&0xff; const s = b.toString("base64"); return Buffer.from(s,"base64").equals(b); })(), true);
chk("btoa 1000 bytes", (() => { const b = Buffer.alloc(1000); for (let i=0;i<1000;i++) b[i]=i&0xff; return btoa(b.toString("latin1")) === b.toString("base64"); })(), true);

// crypto over Buffer (exercises base64url + utf8 paths)
const c = require("crypto");
chk("sha256 hex", c.createHash("sha256").update("hello").digest("hex"), require("crypto").createHash("sha256").update(Buffer.from("hello")).digest("hex"));
chk("sha256 base64", c.createHash("sha256").update("hello").digest("base64"), c.createHash("sha256").update(Buffer.from("hello")).digest("base64"));
const kp = c.generateKeyPairSync("ec", { namedCurve: "P-256", privateKeyEncoding: { type: "pkcs8", format: "pem" }, publicKeyEncoding: { type: "spki", format: "pem" } });
const sig = c.sign("sha256", Buffer.from("secret"), kp.privateKey);
chk("sign/verify roundtrip", c.verify("sha256", Buffer.from("secret"), kp.publicKey, sig), true);
chk("verify rejects wrong msg", c.verify("sha256", Buffer.from("other"), kp.publicKey, sig), false);
chk("pkcs8 PEM header", /^-----BEGIN PRIVATE KEY-----\n/.test(kp.privateKey), true);
chk("spki PEM header", /^-----BEGIN PUBLIC KEY-----\n/.test(kp.publicKey), true);
chk("PEM body is valid base64", c.verify("sha256", Buffer.from("secret"), kp.publicKey, c.sign("sha256", Buffer.from("secret"), kp.privateKey)), true);
const rsa = c.generateKeyPairSync("rsa", { modulusLength: 2048, privateKeyEncoding: { type: "pkcs8", format: "pem" }, publicKeyEncoding: { type: "spki", format: "pem" } });
const rsig = c.sign("sha256", Buffer.from("secret"), rsa.privateKey);
chk("rsa sign/verify", c.verify("sha256", Buffer.from("secret"), rsa.publicKey, rsig), true);
chk("rsa PEM ok", c.verify("sha256", Buffer.from("secret"), rsa.publicKey, c.sign("sha256", Buffer.from("secret"), rsa.privateKey)), true);

console.log(fail === 0 ? "\nALL SMOKE TESTS PASSED" : `\n${fail} SMOKE TESTS FAILED`);
process.exit(fail === 0 ? 0 : 1);
