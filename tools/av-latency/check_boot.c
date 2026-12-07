/* Runs the AVSYNC boot sector (from make_disk.py) on the c68k core with a fake
 * vertical display signal, and checks the flash and the OPM key on/off happen
 * together, last FLASH frames and repeat every PERIOD frames.
 *
 *   cc -w -DC68K_NO_JUMP_TABLE -DHAVE_C68K -I"X68000 Shared/px68k/m68000" \
 *      -I"X68000 Shared/px68k/x68k" -o /tmp/check_boot tools/av-latency/check_boot.c \
 *      "X68000 Shared/px68k/m68000/c68k/c68k.c" "X68000 Shared/px68k/m68000/c68k/c68kexec.c"
 *   /tmp/check_boot AVSYNC.XDF.bin
 */
#include <stdio.h>
#include <string.h>

#include "c68k/c68k.h"

enum { FRAME = 166667, DISPLAY = 140000, FLASH = 3, PERIOD = 60 };

static unsigned char mem[0x10000];
static long long now;               /* cycles since reset */
static unsigned opm_reg, opm[256];
static int failures;

static long long frame_of(long long t) { return t / FRAME; }

static u32 FASTCALL read_byte(const u32 adr)
{
    if (adr < sizeof(mem)) return mem[adr ^ 1];
    if (adr == 0xE88001) return (now % FRAME) < DISPLAY ? 0x13 : 0x03;
    if (adr == 0xE90003) return 0x00;
    printf("FAIL: read from $%06X\n", adr); failures++;
    return 0xff;
}
static u32 FASTCALL read_word(const u32 adr)
{
    if (adr < sizeof(mem) - 1) return (mem[adr ^ 1] << 8) | mem[(adr + 1) ^ 1];
    printf("FAIL: word read from $%06X\n", adr); failures++;
    return 0xffff;
}

static long long on_events[16], off_events[16], white_events[16], black_events[16];
static int n_on, n_off, n_white, n_black;

static void FASTCALL write_byte(const u32 adr, u32 data)
{
    data &= 0xff;
    if (adr < sizeof(mem)) { mem[adr ^ 1] = (unsigned char)data; return; }
    if (adr == 0xE90001) { opm_reg = data; return; }
    if (adr == 0xE90003) {
        opm[opm_reg] = data;
        if (opm_reg == 0x08 && now > FRAME / 2) {
            if (data == 0x78 && n_on < 16) on_events[n_on++] = now;
            if (data == 0x00 && n_off < 16) off_events[n_off++] = now;
        }
        return;
    }
    printf("FAIL: write $%02X to $%06X\n", data, adr); failures++;
}
static void FASTCALL write_word(const u32 adr, u32 data)
{
    if (adr < sizeof(mem) - 1) { mem[adr ^ 1] = data >> 8; mem[(adr + 1) ^ 1] = data; return; }
    if (adr == 0xE82200) {
        if (data == 0xFFFF && n_white < 16) white_events[n_white++] = now;
        if (data == 0x0000 && n_black < 16) black_events[n_black++] = now;
        return;
    }
    printf("FAIL: word write $%04X to $%06X\n", data, adr); failures++;
}
static s32 FASTCALL int_ack(s32 level) { (void)level; return C68K_INT_ACK_AUTOVECTOR; }

#define CHECK(cond, ...) do { if (cond) { printf("PASS: "); } else { printf("FAIL: "); failures++; } \
    printf(__VA_ARGS__); printf("\n"); } while (0)

int main(int argc, char **argv)
{
    FILE *f = fopen(argc > 1 ? argv[1] : "AVSYNC.XDF.bin", "rb");
    unsigned char boot[1024];
    size_t n;
    int i;
    if (!f) { perror("open"); return 1; }
    n = fread(boot, 1, sizeof boot, f);
    fclose(f);

    for (i = 0; i < (int)n; i++) mem[(0x2000 + i) ^ 1] = boot[i];
    /* vectors: SSP $8000, PC $2000 (the IPL jumps to the boot sector in supervisor mode) */
    mem[0 ^ 1] = 0; mem[1 ^ 1] = 0; mem[2 ^ 1] = 0x80; mem[3 ^ 1] = 0;
    mem[4 ^ 1] = 0; mem[5 ^ 1] = 0; mem[6 ^ 1] = 0x20; mem[7 ^ 1] = 0;

    C68k_Init(&C68K, int_ack);
    C68k_Set_ReadB(&C68K, read_byte);
    C68k_Set_ReadW(&C68K, read_word);
    C68k_Set_WriteB(&C68K, write_byte);
    C68k_Set_WriteW(&C68K, write_word);
    C68k_Set_Fetch(&C68K, 0x000000, 0x00ffff, (pointer)mem);
    C68k_Reset(&C68K);

    while (now < (long long)FRAME * 200) {     /* 200 frames: three flashes */
        s32 done = C68k_Exec(&C68K, 40);
        if (done <= 0) { printf("FAIL: CPU stopped (%d) at PC $%06X\n", done, C68k_Get_PC(&C68K)); return 1; }
        now += done;
    }

    CHECK(opm[0x20] == 0xC7 && opm[0x28] == 0x5A && opm[0x60] == 0x08 && opm[0x80] == 0x1F && opm[0xE0] == 0x0F,
          "OPM channel 0 set up (CON %02X KC %02X TL %02X AR %02X RR %02X)",
          opm[0x20], opm[0x28], opm[0x60], opm[0x80], opm[0xE0]);
    CHECK(n_white >= 3 && n_on >= 3 && n_black >= 3 && n_off >= 3,
          "flashes %d, key ons %d, back to black %d, key offs %d", n_white, n_on, n_black, n_off);
    for (i = 0; i < 3 && i < n_white && i < n_on && i < n_black && i < n_off; i++) {
        long long fw = frame_of(white_events[i]), fb = frame_of(black_events[i]);
        CHECK(white_events[i] % FRAME < 2000, "flash %d starts at the top of display (cycle %lld in frame %lld)",
              i, white_events[i] % FRAME, fw);
        CHECK(on_events[i] - white_events[i] < 500, "key on %d is %lld cycles after the flash", i,
              on_events[i] - white_events[i]);
        CHECK(fb - fw == FLASH, "flash %d lasts %lld frames", i, fb - fw);
        CHECK(off_events[i] - black_events[i] < 500, "key off %d is %lld cycles after black", i,
              off_events[i] - black_events[i]);
        if (i > 0)
            CHECK(fw - frame_of(white_events[i - 1]) == PERIOD, "flash %d comes %lld frames after the last", i,
                  fw - frame_of(white_events[i - 1]));
    }
    printf(failures ? "%d failure(s)\n" : "all passed\n", failures);
    return failures != 0;
}
