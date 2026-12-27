/* port/macos/drive/look.c: lets driven.py read the memory of the running game. It is a library of its own, put into the
   loader's process with DYLD_INSERT_LIBRARIES: the application has none of it. A thread answers at the socket that
   HALO2_PORT_MACOS_LOOK names. A question is two numbers of 4 bytes, an address of the game's and a size; the answer is
   the size read, 0 where that memory cannot be read, and the bytes. Nothing is written into the game. */
#include <fcntl.h>
#include <mach/mach.h>
#include <mach/mach_vm.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include "../pass/guest_bias.h"

#define SIZE_MOST (1u << 20)

static int whole(int s, void *bytes, size_t size, int out)
{
    for (char *at = bytes; size;) {
        ssize_t n = out ? write(s, at, size) : read(s, at, size);
        if (n <= 0)
            return 0;
        at += n;
        size -= (size_t)n;
    }
    return 1;
}

static void *answer(void *listener)
{
    static char reply[4 + SIZE_MOST];
    for (;;) {
        int on = 1, s = accept((int)(intptr_t)listener, NULL, NULL);
        if (s < 0)
            return NULL;
        setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof(on));
        for (uint32_t question[2]; whole(s, question, sizeof(question), 0);) {
            mach_vm_size_t got = 0;
            uint32_t size = question[1];
            if (size > SIZE_MOST ||
                mach_vm_read_overwrite(mach_task_self(), GUEST_BIAS | question[0], size,
                                       (mach_vm_address_t)(reply + 4), &got) != KERN_SUCCESS || got != size)
                size = 0;
            memcpy(reply, &size, 4);
            if (!whole(s, reply, 4 + size, 1))
                break;
        }
        close(s);
    }
}

__attribute__((constructor)) static void begin(void)
{
    const char *path = getenv("HALO2_PORT_MACOS_LOOK");
    struct sockaddr_un at = { .sun_family = AF_UNIX };
    pthread_t thread;
    int s;
    if (!path || strlen(path) >= sizeof(at.sun_path))
        return;
    strcpy(at.sun_path, path);
    unlink(path);
    s = socket(AF_UNIX, SOCK_STREAM, 0);
    /* the loader may begin itself anew (host/window.c): a socket left to that one would take calls nobody answers */
    if (s < 0 || fcntl(s, F_SETFD, FD_CLOEXEC) || bind(s, (struct sockaddr *)&at, sizeof(at)) || listen(s, 1) ||
        pthread_create(&thread, NULL, answer, (void *)(intptr_t)s))
        return;
    pthread_detach(thread);
}
