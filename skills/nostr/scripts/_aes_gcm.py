"""AES-GCM decryption for received files, because Python's standard library has none.

Not constant-time: use it only for keys that protect one file, never for a Nostr key.
"""
import hmac
import struct


def _build_tables():
    exp, log, value = [0] * 255, [0] * 256, 1
    for power in range(255):
        exp[power], log[value] = value, power
        value ^= (value << 1) ^ (0x11B if value & 0x80 else 0)
    sbox = []
    for byte in range(256):
        inverse = exp[-log[byte] % 255] if byte else 0
        rotated = inverse ^ inverse << 1 ^ inverse << 2 ^ inverse << 3 ^ inverse << 4
        sbox.append((rotated ^ rotated >> 8) & 0xFF ^ 0x63)
    rounds = []
    for s in sbox:
        double = (s << 1) ^ (0x11B if s & 0x80 else 0)
        rounds.append(double << 24 | s << 16 | s << 8 | double ^ s)
    return sbox, [[w >> 8 * n | (w << 32 - 8 * n) & 0xFFFFFFFF for w in rounds] for n in range(4)]


_SBOX, _ROUNDS = _build_tables()


def _expand_key(key):
    size = len(key) // 4
    words = list(struct.unpack(f">{size}I", key))
    rcon = 1
    for i in range(size, 4 * (size + 7)):
        word = words[-1]
        if i % size == 0:
            word = (word << 8 | word >> 24) & 0xFFFFFFFF
        if i % size == 0 or (size == 8 and i % size == 4):
            word = int.from_bytes(bytes(_SBOX[b] for b in word.to_bytes(4, "big")), "big")
        if i % size == 0:
            word ^= rcon << 24
            rcon = rcon << 1 ^ (0x11B if rcon & 0x80 else 0)
        words.append(words[i - size] ^ word)
    return words


def _encrypt_block(words, a, b, c, d):
    t0, t1, t2, t3 = _ROUNDS
    a, b, c, d = a ^ words[0], b ^ words[1], c ^ words[2], d ^ words[3]
    last = len(words) - 4
    for i in range(4, last, 4):
        a, b, c, d = (
            t0[a >> 24] ^ t1[b >> 16 & 255] ^ t2[c >> 8 & 255] ^ t3[d & 255] ^ words[i],
            t0[b >> 24] ^ t1[c >> 16 & 255] ^ t2[d >> 8 & 255] ^ t3[a & 255] ^ words[i + 1],
            t0[c >> 24] ^ t1[d >> 16 & 255] ^ t2[a >> 8 & 255] ^ t3[b & 255] ^ words[i + 2],
            t0[d >> 24] ^ t1[a >> 16 & 255] ^ t2[b >> 8 & 255] ^ t3[c & 255] ^ words[i + 3],
        )
    s = _SBOX
    return struct.pack(
        ">4I",
        (s[a >> 24] << 24 | s[b >> 16 & 255] << 16 | s[c >> 8 & 255] << 8 | s[d & 255]) ^ words[last],
        (s[b >> 24] << 24 | s[c >> 16 & 255] << 16 | s[d >> 8 & 255] << 8 | s[a & 255]) ^ words[last + 1],
        (s[c >> 24] << 24 | s[d >> 16 & 255] << 16 | s[a >> 8 & 255] << 8 | s[b & 255]) ^ words[last + 2],
        (s[d >> 24] << 24 | s[a >> 16 & 255] << 16 | s[b >> 8 & 255] << 8 | s[c & 255]) ^ words[last + 3],
    )


def _ghash(subkey, data):
    """GHASH of data, which must be a whole number of 16-byte blocks."""
    powers = [int.from_bytes(subkey, "big")]
    for _ in range(127):
        powers.append(powers[-1] >> 1 ^ (0xE1 << 120 if powers[-1] & 1 else 0))
    tables = []
    for position in range(0, 128, 8):
        table = [0] * 256
        for bit in range(8):
            step = 128 >> bit
            for byte in range(step, 256, 2 * step):
                for low in range(step):
                    table[byte + low] ^= powers[position + bit]
        tables.append(table)
    total = 0
    for start in range(0, len(data), 16):
        block = (total ^ int.from_bytes(data[start:start + 16], "big")).to_bytes(16, "big")
        total = 0
        for table, byte in zip(tables, block):
            total ^= table[byte]
    return total.to_bytes(16, "big")


def _padded(data):
    return data + bytes(-len(data) % 16)


def decrypt(key, nonce, data):
    """Returns the plaintext of data, which ends with the 16-byte tag. Raises ValueError if it does not check out."""
    if len(key) not in (16, 24, 32) or not nonce or len(data) < 16:
        raise ValueError("bad AES-GCM key, nonce or data")
    words = _expand_key(key)
    subkey = _encrypt_block(words, 0, 0, 0, 0)
    ciphertext, tag = data[:-16], data[-16:]
    if len(nonce) == 12:
        first = nonce + b"\0\0\0\1"
    else:
        first = _ghash(subkey, _padded(nonce) + struct.pack(">2Q", 0, 8 * len(nonce)))
    a, b, c, counter = struct.unpack(">4I", first)
    digest = _ghash(subkey, _padded(ciphertext) + struct.pack(">2Q", 0, 8 * len(ciphertext)))
    expected = bytes(x ^ y for x, y in zip(digest, _encrypt_block(words, a, b, c, counter)))
    if not hmac.compare_digest(expected, tag):
        raise ValueError("wrong key, or the file was changed")
    stream = b"".join(
        _encrypt_block(words, a, b, c, (counter + n) & 0xFFFFFFFF) for n in range(1, (len(ciphertext) + 15) // 16 + 1)
    )[:len(ciphertext)]
    return (int.from_bytes(ciphertext, "big") ^ int.from_bytes(stream, "big")).to_bytes(len(ciphertext), "big")
