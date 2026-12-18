/*
 * IMA ADPCM encoder matching the KognitPod server decoder (app/audio.py).
 *
 * Rules the server relies on:
 *   - 4 bits per sample, LOW nibble = first sample of the pair
 *   - predictor = 0 and step index = 0 at the START OF EVERY CHUNK (state is NOT carried between chunks)
 *   - input: 16-bit signed mono PCM, normally 16 kHz
 * Upload the output with:  POST /sessions/{id}/chunks?seq=N&fmt=ima_adpcm&sample_rate=16000
 *
 * Works on ESP32 (Arduino or ESP-IDF) and on a PC (see the test at the bottom).
 */
#include <stddef.h>
#include <stdint.h>

static const int16_t STEP[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97,
    107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
    5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
    27086, 29794, 32767};
static const int8_t INDEX_ADJ[16] = {-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8};

/* Encodes n samples into out (needs (n+1)/2 bytes). Returns the number of bytes written. */
size_t ima_adpcm_encode(const int16_t *pcm, size_t n, uint8_t *out) {
    int32_t predictor = 0;
    int index = 0;
    size_t bytes = 0;
    for (size_t i = 0; i < n; i++) {
        int32_t diff = pcm[i] - predictor;
        uint8_t nib = 0;
        if (diff < 0) { nib = 8; diff = -diff; }
        int32_t step = STEP[index], temp = step;
        if (diff >= temp) { nib |= 4; diff -= temp; }
        temp >>= 1;
        if (diff >= temp) { nib |= 2; diff -= temp; }
        temp >>= 1;
        if (diff >= temp) { nib |= 1; }

        /* reconstruct exactly as the decoder will */
        int32_t d = step >> 3;
        if (nib & 1) d += step >> 2;
        if (nib & 2) d += step >> 1;
        if (nib & 4) d += step;
        if (nib & 8) d = -d;
        predictor += d;
        if (predictor > 32767) predictor = 32767;
        if (predictor < -32768) predictor = -32768;
        index += INDEX_ADJ[nib];
        if (index < 0) index = 0;
        if (index > 88) index = 88;

        if (i & 1) out[bytes++] |= (uint8_t)(nib << 4);
        else out[bytes] = nib;
    }
    if (n & 1) bytes++;  /* odd sample count: last high nibble stays 0 */
    return bytes;
}

#ifdef KP_ADPCM_TEST
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    if (argc < 3) return 1;
    FILE *f = fopen(argv[1], "rb"); fseek(f, 0, SEEK_END); long len = ftell(f); fseek(f, 0, SEEK_SET);
    size_t n = (size_t)len / 2; int16_t *pcm = malloc(n * 2); fread(pcm, 2, n, f); fclose(f);
    uint8_t *out = calloc(n / 2 + 2, 1); size_t m = ima_adpcm_encode(pcm, n, out);
    f = fopen(argv[2], "wb"); fwrite(out, 1, m, f); fclose(f);
    return 0;
}
#endif
