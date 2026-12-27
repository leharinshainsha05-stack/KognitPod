"""Audio helpers for what the pendant (and browsers) actually send.

Supported chunk formats (`fmt`):
  pcm16      raw little-endian signed 16-bit mono PCM            -> wrapped into WAV here
  ima_adpcm  raw IMA/DVI ADPCM nibble stream, 4 bits/sample      -> decoded to PCM16 here
             (low nibble first; predictor=0, step index=0 at the START OF EVERY CHUNK)
  wav, webm, ogg, mp3, m4a, mp4, flac   already a container      -> passed straight to the ASR provider
"""
import audioop
import struct

CONTAINER_FORMATS = {
    "wav": ("audio.wav", "audio/wav"),
    "webm": ("audio.webm", "audio/webm"),
    "ogg": ("audio.ogg", "audio/ogg"),
    "mp3": ("audio.mp3", "audio/mpeg"),
    "m4a": ("audio.m4a", "audio/mp4"),
    "mp4": ("audio.mp4", "audio/mp4"),
    "flac": ("audio.flac", "audio/flac"),
}
RAW_FORMATS = {"pcm16", "ima_adpcm"}
ALL_FORMATS = set(CONTAINER_FORMATS) | RAW_FORMATS

MIME_TO_FMT = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/webm": "webm",
    "video/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/flac": "flac",
    "audio/l16": "pcm16",
}

_STEP = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97,
    107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
    5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
    27086, 29794, 32767,
]
_INDEX = [-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8]


def _clamp(v: int, lo: int, hi: int) -> int:
    return lo if v < lo else hi if v > hi else v


def _step(predictor: int, index: int, nib: int) -> tuple[int, int]:
    step = _STEP[index]
    diff = step >> 3
    if nib & 1:
        diff += step >> 2
    if nib & 2:
        diff += step >> 1
    if nib & 4:
        diff += step
    if nib & 8:
        diff = -diff
    predictor = _clamp(predictor + diff, -32768, 32767)
    index = _clamp(index + _INDEX[nib], 0, 88)
    return predictor, index


def ima_adpcm_decode(data: bytes) -> bytes:
    """IMA ADPCM (4-bit) -> PCM16 little-endian. Low nibble is the first sample of each byte."""
    predictor, index = 0, 0
    out = bytearray()
    for byte in data:
        for nib in (byte & 0x0F, byte >> 4):
            predictor, index = _step(predictor, index, nib)
            out += struct.pack("<h", predictor)
    return bytes(out)


def ima_adpcm_encode(pcm: bytes) -> bytes:
    """PCM16 LE -> IMA ADPCM. Used by tests/demo script; mirrors what the firmware must do."""
    n = len(pcm) // 2
    samples = struct.unpack("<%dh" % n, pcm[: n * 2])
    predictor, index = 0, 0
    nibbles = []
    for s in samples:
        diff = s - predictor
        sign = 0
        if diff < 0:
            sign = 8
            diff = -diff
        step = _STEP[index]
        nib = 0
        temp = step
        if diff >= temp:
            nib |= 4
            diff -= temp
        temp >>= 1
        if diff >= temp:
            nib |= 2
            diff -= temp
        temp >>= 1
        if diff >= temp:
            nib |= 1
        nib |= sign
        predictor, index = _step(predictor, index, nib)
        nibbles.append(nib)
    if len(nibbles) % 2:
        nibbles.append(0)
    return bytes(nibbles[i] | (nibbles[i + 1] << 4) for i in range(0, len(nibbles), 2))


def strip_wav_header(blob: bytes, sample_rate: int = 16000, channels: int = 1) -> tuple[bytes, int, int]:
    """Return (pcm16_bytes, sample_rate, channels), stripping a 44-byte RIFF/WAVE header if present."""
    if len(blob) > 44 and blob[:4] == b"RIFF" and blob[8:12] == b"WAVE":
        ch = struct.unpack_from("<H", blob, 22)[0] or channels
        sr = struct.unpack_from("<I", blob, 24)[0] or sample_rate
        return blob[44:], sr, ch
    return blob, sample_rate, channels


def decode_chunk_to_pcm16(
    blob: bytes,
    fmt: str,
    sample_rate: int = 16000,
    channels: int = 1,
) -> tuple[bytes | None, int, int]:
    """Decode raw/WAV chunk bytes into PCM16 LE. Returns (None, sr, ch) for compressed containers."""
    norm_fmt = (fmt or "pcm16").lower()
    if norm_fmt == "pcm16":
        usable = blob[: len(blob) - (len(blob) % 2)]
        return usable, sample_rate or 16000, channels or 1
    if norm_fmt == "ima_adpcm":
        pcm = ima_adpcm_decode(blob)
        return pcm, sample_rate or 16000, channels or 1
    if norm_fmt == "wav":
        pcm, sr, ch = strip_wav_header(blob, sample_rate or 16000, channels or 1)
        usable = pcm[: len(pcm) - (len(pcm) % 2)]
        return usable, sr, ch
    return None, sample_rate or 16000, channels or 1


def pcm16_rms(pcm: bytes, sample_width: int = 2) -> float:
    """Compute RMS energy of PCM16 audio for silence/VAD gating."""
    if not pcm or len(pcm) < sample_width:
        return 0.0
    usable = pcm[: len(pcm) - (len(pcm) % sample_width)]
    return float(audioop.rms(usable, sample_width))


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    byte_rate = sample_rate * channels * 2
    header = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, byte_rate, channels * 2, 16)
    header += b"data" + struct.pack("<I", len(pcm))
    return header + pcm


def pcm_duration_s(pcm: bytes, sample_rate: int, channels: int = 1) -> float:
    return len(pcm) / float(sample_rate * channels * 2) if sample_rate and channels else 0.0


def prepare_for_asr(data: bytes, fmt: str, sample_rate: int, channels: int) -> tuple[bytes, str, str, float | None]:
    """Returns (bytes, filename, mime, duration_hint_seconds)."""
    norm_fmt = (fmt or "pcm16").lower()
    if norm_fmt == "pcm16":
        wav = pcm16_to_wav(data, sample_rate, channels)
        return wav, "audio.wav", "audio/wav", pcm_duration_s(data, sample_rate, channels)
    if norm_fmt == "ima_adpcm":
        pcm = ima_adpcm_decode(data)
        wav = pcm16_to_wav(pcm, sample_rate, channels)
        return wav, "audio.wav", "audio/wav", pcm_duration_s(pcm, sample_rate, channels)
    name, mime = CONTAINER_FORMATS[norm_fmt]
    return data, name, mime, None