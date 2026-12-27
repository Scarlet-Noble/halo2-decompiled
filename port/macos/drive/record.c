/* port/macos/drive/record.c: what the game's thread does, every millisecond, for frames.py. It is a library of its own, put
   into the loader's process with DYLD_INSERT_LIBRARIES: the application has none of it. HALO2_PORT_MACOS_RECORD names the
   file it writes: rows of the wall clock, the thread's processor time (both in nanoseconds) and up to DEEP addresses, the
   place it is at first and then those it returns to. FILE.map has where each library lies. */
#include <mach/mach.h>
#include <mach/mach_vm.h>
#include <mach-o/dyld.h>
#include <pthread.h>
#include <stdint.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "../pass/guest_bias.h"

#define DEEP 28 /* frames.py has the same number */

struct row {
    uint64_t wall, worked, at[DEEP];
};

static thread_t game;
static FILE *names;

/* the frame at ADDRESS: the frame before it and the place it returns to; 0 where there is no memory */
static int frame_read(uint64_t address, uint64_t frame[2])
{
    mach_vm_size_t got = 0;
    return mach_vm_read_overwrite(mach_task_self(), address, 16, (mach_vm_address_t)frame, &got) == KERN_SUCCESS && got == 16;
}

/* the thread's addresses. It stands still meanwhile, for some microseconds: nothing here may take a lock it could hold */
static int places(uint64_t at[DEEP])
{
    arm_thread_state64_t state;
    mach_msg_type_number_t count = ARM_THREAD_STATE64_COUNT;
    int n = 0;
    if (thread_suspend(game))
        return 0;
    if (!thread_get_state(game, ARM_THREAD_STATE64, (thread_state_t)&state, &count)) {
        uint64_t frame = arm_thread_state64_get_fp(state), next[2];
        at[n++] = arm_thread_state64_get_pc(state);
        at[n++] = arm_thread_state64_get_lr(state);
        while (n < DEEP && frame && !(frame & 7) && frame_read(frame, next)) {
            at[n++] = next[1] & 0x7fffffffffffull; /* without the signature of a return address */
            if (next[0] <= frame)
                break;
            frame = next[0];
        }
    }
    thread_resume(game);
    return 1;
}

/* Names in libraries, one "address name" a line, each address once. The system's libraries are in no file that frames.py
   could read, and some are opened later than this one. The game's thread runs meanwhile: dladdr may take a lock */
static void name_new(const uint64_t at[DEEP], FILE *names)
{
    static uint64_t seen[1 << 16]; /* by the address; full after 60,000 */
    static int count;
    for (int i = 0; i < DEEP && at[i]; i++) {
        uint64_t place = (at[i] >> 2) * 0x9e3779b97f4a7c15ull >> 48;
        Dl_info info;
        if (at[i] >= GUEST_BIAS && at[i] < GUEST_BIAS + (1ull << 32))
            continue; /* the game's own code, which game.elf names */
        while (seen[place] && seen[place] != at[i])
            place = (place + 1) & 0xffff;
        if (seen[place] || count >= 60000)
            continue;
        seen[place] = at[i];
        count++;
        /* (the loader's own are read from its file, with those that dladdr does not know) */
        if (dladdr((void *)at[i], &info) && info.dli_sname && info.dli_fbase != _dyld_get_image_header(0))
            fprintf(names, "%llx %s\n", (unsigned long long)at[i], info.dli_sname);
    }
}

static void *record(void *file)
{
    /* above the game's thread (host/compat.c): put aside while that stands still, this one would make it late */
    struct sched_param rank = {.sched_priority = 47};
    pthread_setschedparam(pthread_self(), SCHED_RR, &rank);
    for (;;) {
        struct row row = {0};
        thread_extended_info_data_t info;
        mach_msg_type_number_t count = THREAD_EXTENDED_INFO_COUNT;
        usleep(900);
        if (thread_info(game, THREAD_EXTENDED_INFO, (thread_info_t)&info, &count))
            return NULL;
        row.worked = info.pth_user_time + info.pth_system_time;
        row.wall = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        if (!places(row.at))
            return NULL;
        fwrite(&row, sizeof(row), 1, file);
        name_new(row.at, names);
    }
}

__attribute__((constructor)) static void begin(void)
{
    const char *path = getenv("HALO2_PORT_MACOS_RECORD");
    char map[1100];
    pthread_t thread;
    FILE *file, *list;
    if (!path || !*path)
        return;
    /* (the loader may begin itself anew, host/window.c: that one has to get this library too, and not these files) */
    snprintf(map, sizeof(map), "%s.map", path);
    file = fopen(path, "wbe");
    list = fopen(map, "we");
    snprintf(map, sizeof(map), "%s.names", path);
    names = fopen(map, "we");
    if (!file || !list || !names)
        return;
    setvbuf(names, NULL, _IOLBF, 0); /* (the driver ends the game without a word) */
    for (uint32_t i = 0; i < _dyld_image_count(); i++)
        fprintf(list, "%lx %lx %s\n", (unsigned long)_dyld_get_image_header(i), (unsigned long)_dyld_get_image_vmaddr_slide(i),
                _dyld_get_image_name(i));
    fclose(list);
    game = mach_thread_self();
    if (!pthread_create(&thread, NULL, record, file))
        pthread_detach(thread);
}
