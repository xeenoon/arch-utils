/* One Wayland selection, one set of MIME offers, at most one history transfer. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <signal.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <unistd.h>
#include <wayland-client.h>

#include "data-control.h"

static const char *const formats[] = {
    "image/png", "text/plain;charset=utf-8", "UTF8_STRING", "STRING", "TEXT", "text/plain",
};
#define NUM_FORMATS (sizeof(formats) / sizeof(formats[0]))

struct offer_info {
    size_t preferred;
    bool sensitive;
};

static void offered(void *data, struct ext_data_control_offer_v1 *offer, const char *mime) {
    (void)offer;
    struct offer_info *info = data;
    if (strcmp(mime, "x-kde-passwordManagerHint") == 0)
        info->sensitive = true;
    for (size_t i = 0; i < info->preferred; ++i) {
        if (strcmp(mime, formats[i]) == 0) {
            info->preferred = i;
            break;
        }
    }
}

static const struct ext_data_control_offer_v1_listener offer_listener = {.offer = offered};

static void data_offer(void *data, struct ext_data_control_device_v1 *device,
                       struct ext_data_control_offer_v1 *offer) {
    (void)data;
    (void)device;
    struct offer_info *info = calloc(1, sizeof(*info));
    if (!info)
        exit(EXIT_FAILURE);
    info->preferred = NUM_FORMATS;
    ext_data_control_offer_v1_add_listener(offer, &offer_listener, info);
}

/* stdout is a private SOCK_SEQPACKET endpoint, not a log. Transfer only a
 * format tag and the read end of the pipe, never clipboard bytes or paths. */
static bool pass_pipe(int fd, char kind) {
    struct iovec tag = {.iov_base = &kind, .iov_len = 1};
    union {
        struct cmsghdr align;
        char bytes[CMSG_SPACE(sizeof(fd))];
    } control = {0};
    struct msghdr message = {
        .msg_iov = &tag, .msg_iovlen = 1,
        .msg_control = control.bytes, .msg_controllen = sizeof(control.bytes),
    };
    struct cmsghdr *header = CMSG_FIRSTHDR(&message);
    header->cmsg_level = SOL_SOCKET;
    header->cmsg_type = SCM_RIGHTS;
    header->cmsg_len = CMSG_LEN(sizeof(fd));
    memcpy(CMSG_DATA(header), &fd, sizeof(fd));
    return sendmsg(STDOUT_FILENO, &message, MSG_DONTWAIT | MSG_NOSIGNAL) == 1;
}

static void discard(void *data, struct ext_data_control_device_v1 *device,
                    struct ext_data_control_offer_v1 *offer) {
    (void)data;
    (void)device;
    if (offer) {
        free(ext_data_control_offer_v1_get_user_data(offer));
        ext_data_control_offer_v1_destroy(offer);
    }
}

static void selection(void *data, struct ext_data_control_device_v1 *device,
                      struct ext_data_control_offer_v1 *offer) {
    if (!offer)
        return;
    const struct offer_info *info = ext_data_control_offer_v1_get_user_data(offer);
    int pipe_fd[2];
    if (!info->sensitive && info->preferred < NUM_FORMATS && pipe2(pipe_fd, O_CLOEXEC) == 0) {
        if (pass_pipe(pipe_fd[0], info->preferred == 0 ? 'i' : 't'))
            ext_data_control_offer_v1_receive(offer, formats[info->preferred], pipe_fd[1]);
        close(pipe_fd[0]);
        close(pipe_fd[1]);
    }
    discard(data, device, offer);
}

static void finished(void *data, struct ext_data_control_device_v1 *device) {
    (void)data;
    ext_data_control_device_v1_destroy(device);
    exit(EXIT_SUCCESS);
}

static const struct ext_data_control_device_v1_listener device_listener = {
    .data_offer = data_offer, .selection = selection, .primary_selection = discard, .finished = finished,
};

struct globals {
    struct wl_seat *seat;
    struct ext_data_control_manager_v1 *manager;
};

static void global(void *data, struct wl_registry *registry, uint32_t id,
                   const char *interface, uint32_t version) {
    (void)version;
    struct globals *globals = data;
    if (!globals->seat && strcmp(interface, wl_seat_interface.name) == 0)
        globals->seat = wl_registry_bind(registry, id, &wl_seat_interface, 1);
    if (!globals->manager && strcmp(interface, ext_data_control_manager_v1_interface.name) == 0)
        globals->manager = wl_registry_bind(registry, id, &ext_data_control_manager_v1_interface, 1);
}

static void removed(void *data, struct wl_registry *registry, uint32_t id) {
    (void)data;
    (void)registry;
    (void)id;
}

int main(int argc, char **argv) {
    /* Recheck the expected PID after installing the signal to cover a parent
     * that died between fork and prctl. Never attach to another session. */
    if (argc != 2 || prctl(PR_SET_PDEATHSIG, SIGTERM) < 0 || getppid() != strtol(argv[1], NULL, 10))
        return EXIT_FAILURE;
    struct wl_display *display = wl_display_connect(NULL);
    if (!display)
        return EXIT_FAILURE;
    struct globals globals = {0};
    const struct wl_registry_listener listener = {.global = global, .global_remove = removed};
    struct wl_registry *registry = wl_display_get_registry(display);
    wl_registry_add_listener(registry, &listener, &globals);
    if (wl_display_roundtrip(display) < 0 || !globals.seat || !globals.manager)
        return EXIT_FAILURE;
    struct ext_data_control_device_v1 *device =
        ext_data_control_manager_v1_get_data_device(globals.manager, globals.seat);
    ext_data_control_device_v1_add_listener(device, &device_listener, NULL);
    while (wl_display_dispatch(display) >= 0) {}
    wl_display_disconnect(display);
    return EXIT_SUCCESS;
}
