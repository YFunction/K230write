/* K230 UART2 pinmux tool: sets io11=UART2_TXD, io12=UART2_RXD via /dev/mem mmap.
 * Values mirror the working UART0/UART3 pin config (0x088f TXD / 0x090f RXD)
 * with func_sel changed from 1 to 2 (alt2 = UART2 on io11/io12).
 *   io11 TXD = 0x108f  (func_sel=2, oe=1)
 *   io12 RXD = 0x110f  (func_sel=2, ie=1)
 */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <unistd.h>

#define IOMUX_BASE 0x91105000UL
#define IO11 11
#define IO12 12
#define TXD 0x108fU
#define RXD 0x110fU

int main(int argc, char **argv) {
    uint32_t txd = TXD, rxd = RXD;
    if (argc == 3) {
        txd = (uint32_t)strtoul(argv[1], NULL, 0);
        rxd = (uint32_t)strtoul(argv[2], NULL, 0);
    }
    int fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (fd < 0) { perror("open /dev/mem"); return 1; }
    volatile uint32_t *p = mmap(NULL, 0x1000, PROT_READ | PROT_WRITE, MAP_SHARED, fd, IOMUX_BASE);
    if (p == MAP_FAILED) { perror("mmap"); return 1; }

    uint32_t b11 = p[IO11], b12 = p[IO12];
    p[IO11] = txd;
    p[IO12] = rxd;
    __asm__ __volatile__("fence w,w" ::: "memory");
    __asm__ __volatile__("fence rw,rw" ::: "memory");

    uint32_t a11 = p[IO11], a12 = p[IO12];
    printf("io11: 0x%04x -> 0x%04x (want 0x%04x)\n", b11 & 0xffff, a11 & 0xffff, txd);
    printf("io12: 0x%04x -> 0x%04x (want 0x%04x)\n", b12 & 0xffff, a12 & 0xffff, rxd);
    /* 只比较可写的 14 位（bit31 是只读输入 DI，bit30:14 保留） */
    const uint32_t W = 0x3fffu;
    int ok = ((a11 & W) == (txd & W)) && ((a12 & W) == (rxd & W));
    printf("PINMUX_OK=%s\n", ok ? "true" : "false");

    munmap((void *)p, 0x1000);
    close(fd);
    return ok ? 0 : 1;
}
