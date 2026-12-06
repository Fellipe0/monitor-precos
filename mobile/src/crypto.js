// Chaves, assinatura e criptografia da conversa com o PC. Faz exatamente o que o PC faz em
// app/mobile/crypto.py: eventos Nostr assinados (Schnorr/secp256k1) com o conteúdo comprimido
// (zlib) e cifrado em AES-256-GCM pela chave do pareamento.

import { schnorr } from "@noble/curves/secp256k1";
import { sha256 } from "@noble/hashes/sha256";
import { bytesToHex, hexToBytes, randomBytes } from "@noble/hashes/utils";

const enc = new TextEncoder();
const dec = new TextDecoder();
const NONCE = 12;

export function b64url(bytes) {
  let text = "";
  for (const b of bytes) text += String.fromCharCode(b);
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function unb64url(text) {
  const s = text.replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(s + "=".repeat((4 - (s.length % 4)) % 4));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

export const newPrivateKey = () => bytesToHex(randomBytes(32));
export const publicKey = (privateHex) => bytesToHex(schnorr.getPublicKey(hexToBytes(privateHex)));

function eventId(ev) {
  const serial = JSON.stringify([0, ev.pubkey, ev.created_at, ev.kind, ev.tags, ev.content]);
  return bytesToHex(sha256(enc.encode(serial)));
}

export function signEvent(privateHex, kind, tags, content) {
  const ev = {
    pubkey: publicKey(privateHex),
    created_at: Math.floor(Date.now() / 1000),
    kind,
    tags,
    content,
  };
  ev.id = eventId(ev);
  ev.sig = bytesToHex(schnorr.sign(hexToBytes(ev.id), hexToBytes(privateHex)));
  return ev;
}

export function verifyEvent(ev) {
  try {
    if (eventId(ev) !== ev.id) return false;
    return schnorr.verify(hexToBytes(ev.sig), hexToBytes(ev.id), hexToBytes(ev.pubkey));
  } catch {
    return false;
  }
}

async function transform(bytes, stream) {
  const piped = new Blob([bytes]).stream().pipeThrough(stream);
  return new Uint8Array(await new Response(piped).arrayBuffer());
}

const aesKey = (secret) =>
  crypto.subtle.importKey("raw", secret, "AES-GCM", false, ["encrypt", "decrypt"]);

export async function encrypt(secret, payload) {
  const nonce = randomBytes(NONCE);
  const packed = await transform(enc.encode(JSON.stringify(payload)), new CompressionStream("deflate"));
  const sealed = new Uint8Array(
    await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce }, await aesKey(secret), packed),
  );
  const out = new Uint8Array(NONCE + sealed.length);
  out.set(nonce);
  out.set(sealed, NONCE);
  return b64url(out);
}

export async function decrypt(secret, content) {
  const raw = unb64url(content);
  const packed = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: raw.slice(0, NONCE) },
    await aesKey(secret),
    raw.slice(NONCE),
  );
  const plain = await transform(new Uint8Array(packed), new DecompressionStream("deflate"));
  return JSON.parse(dec.decode(plain));
}

export async function channelTag(secret, purpose) {
  const prefix = enc.encode(`price-monitor/${purpose}/`);
  const data = new Uint8Array(prefix.length + secret.length);
  data.set(prefix);
  data.set(secret, prefix.length);
  return "pm-" + bytesToHex(sha256(data)).slice(0, 32);
}
