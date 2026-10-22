/* HEXBOT Matrix keyboard V2.3 on Lushan Pi K230 Linux.
 *
 * J4, viewed from the labelled back with the pins pointing down:
 *   C4 C3 C2 C1 U4 U3 U2 U1 are header pins 3..10.
 *   Header pins 1,2,11,12 are unlabelled and must remain disconnected.
 *
 * C1..C4 -> GPIO5,4,3,2 (40-pin physical 11,10,8,7)
 * U1..U4 -> GPIO16,19,18,6 (40-pin physical 19,18,16,13)
 *
 * This program uses GPIO character-device v2. Rows are open drain and idle
 * high (released), so multiple pressed switches cannot short two driven rows.
 * It restores the original IOMUX registers when stopped with SIGINT/SIGTERM.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <linux/gpio.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#define IOMUX_BASE 0x91105000UL
#define IOMUX_SIZE 0x1000UL
#define IO_SEL (7u << 11)
#define IO_IE (1u << 8)
#define IO_OE (1u << 7)
#define IO_PU (1u << 6)
#define IO_PD (1u << 5)
#define IO_ST 1u

static const unsigned int c_pin[4] = {5, 4, 3, 2}; /* C1..C4 */
static const unsigned int u_pin[4] = {16, 19, 18, 6}; /* U1..U4 */
static volatile sig_atomic_t stop_requested;

static void stop_handler(int signum) { (void)signum; stop_requested = 1; }

static void delay_us(long usec)
{
    struct timespec t = {usec / 1000000, (usec % 1000000) * 1000};
    while (nanosleep(&t, &t) && errno == EINTR && !stop_requested) {}
}

static int64_t monotonic_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static int request_lines(int chip, const unsigned int *offsets, unsigned int count,
                         uint64_t flags, int initial_high)
{
    struct gpio_v2_line_request r = {0};
    for (unsigned int i = 0; i < count; ++i) r.offsets[i] = offsets[i];
    snprintf(r.consumer, sizeof(r.consumer), "hexbot-matrix-keypad");
    r.num_lines = count;
    r.config.flags = flags;
    if (initial_high) {
        r.config.num_attrs = 1;
        r.config.attrs[0].attr.id = GPIO_V2_LINE_ATTR_ID_OUTPUT_VALUES;
        r.config.attrs[0].attr.values = (1u << count) - 1u;
        r.config.attrs[0].mask = (1u << count) - 1u;
    }
    if (ioctl(chip, GPIO_V2_GET_LINE_IOCTL, &r) < 0) return -1;
    return r.fd;
}

static int set_rows(int fd, unsigned int values)
{
    struct gpio_v2_line_values v = {.bits = values & 15u, .mask = 15u};
    return ioctl(fd, GPIO_V2_LINE_SET_VALUES_IOCTL, &v);
}

static int get_four(int fd, unsigned int *value)
{
    struct gpio_v2_line_values v = {.mask = 15u};
    if (ioctl(fd, GPIO_V2_LINE_GET_VALUES_IOCTL, &v) < 0) return -1;
    *value = (unsigned int)v.bits & 15u;
    return 0;
}

static void set_pad(volatile uint32_t *iomux, unsigned int pin, int output)
{
    const uint32_t mask = IO_SEL | IO_IE | IO_OE | IO_PU | IO_PD | IO_ST;
    const uint32_t value = output ? IO_IE | IO_OE | IO_ST
                                  : IO_IE | IO_PU | IO_ST;
    iomux[pin] = (iomux[pin] & ~mask) | value; /* alt0 = GPIO */
    __sync_synchronize();
}

int main(int argc, char **argv)
{
    if (argc > 1) {
        fprintf(stderr, "Usage: %s\nPrint C/U press and release events; Ctrl-C stops.\n", argv[0]);
        return argc == 2 && strcmp(argv[1], "--help") == 0 ? 0 : 2;
    }
    signal(SIGINT, stop_handler);
    signal(SIGTERM, stop_handler);

    int chip0 = -1, c_fd = -1, u_fd = -1;
    int mem_fd = -1, rc = 1, pads_changed = 0;
    volatile uint32_t *iomux = MAP_FAILED;
    uint32_t old_c[4] = {0}, old_u[4] = {0};

    chip0 = open("/dev/gpiochip0", O_RDONLY | O_CLOEXEC);
    if (chip0 < 0) { perror("open gpiochip0"); goto done; }

    /* All eight selected header signals are in gpiochip0. */
    u_fd = request_lines(chip0, u_pin, 4, GPIO_V2_LINE_FLAG_INPUT, 0);
    c_fd = request_lines(chip0, c_pin, 4,
                         GPIO_V2_LINE_FLAG_OUTPUT | GPIO_V2_LINE_FLAG_OPEN_DRAIN, 1);
    if (u_fd < 0 || c_fd < 0) {
        perror("request GPIO lines (busy or GPIO v2/open-drain unsupported)");
        goto done;
    }

    mem_fd = open("/dev/mem", O_RDWR | O_SYNC | O_CLOEXEC);
    if (mem_fd < 0) { perror("open /dev/mem"); goto done; }
    iomux = mmap(NULL, IOMUX_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED,
                 mem_fd, IOMUX_BASE);
    if (iomux == MAP_FAILED) { perror("mmap IOMUX"); goto done; }
    for (int i = 0; i < 4; ++i) {
        old_c[i] = iomux[c_pin[i]];
        old_u[i] = iomux[u_pin[i]];
    }
    pads_changed = 1;
    for (int i = 0; i < 4; ++i) set_pad(iomux, u_pin[i], 0);
    for (int i = 0; i < 4; ++i) set_pad(iomux, c_pin[i], 1);

    puts("HEXBOT 4x4 keypad ready. Press keys; Ctrl-C to stop.");
    puts("K numbers are inferred from the front photo; verify C/U pairs by pressing each key.");
    fflush(stdout);

    unsigned int raw = 0, stable = 0;
    int64_t changed_at = monotonic_ms();
    while (!stop_requested) {
        unsigned int sample = 0;
        for (unsigned int c = 0; c < 4; ++c) {
            if (set_rows(c_fd, 15u & ~(1u << c)) < 0) {
                perror("select C line"); goto done;
            }
            delay_us(300);
            unsigned int u_levels;
            if (get_four(u_fd, &u_levels) < 0) {
                perror("read U lines"); goto done;
            }
            for (unsigned int u = 0; u < 4; ++u)
                if (!(u_levels & (1u << u))) sample |= 1u << (u * 4 + c);
        }
        if (set_rows(c_fd, 15u) < 0) { perror("release C lines"); goto done; }
        int64_t now = monotonic_ms();
        if (sample != raw) { raw = sample; changed_at = now; }
        if (raw != stable && now - changed_at >= 20) {
            unsigned int delta = raw ^ stable;
            for (unsigned int i = 0; i < 16; ++i) {
                if (!(delta & (1u << i))) continue;
                printf("C%u U%u K%u? %s\n", i % 4 + 1, i / 4 + 1, i + 1,
                       raw & (1u << i) ? "DOWN" : "UP");
            }
            fflush(stdout);
            stable = raw;
        }
        delay_us(5000);
    }
    rc = 0;

done:
    if (c_fd >= 0) set_rows(c_fd, 15u);
    if (pads_changed) {
        for (int i = 0; i < 4; ++i) iomux[u_pin[i]] = old_u[i];
        for (int i = 0; i < 4; ++i) iomux[c_pin[i]] = old_c[i];
        __sync_synchronize();
    }
    if (iomux != MAP_FAILED) munmap((void *)iomux, IOMUX_SIZE);
    if (mem_fd >= 0) close(mem_fd);
    if (c_fd >= 0) close(c_fd);
    if (u_fd >= 0) close(u_fd);
    if (chip0 >= 0) close(chip0);
    return rc;
}
