/*
 * If not stated otherwise in this file or this component's LICENSE file the
 * following copyright and licenses apply:
 *
 * Copyright 2026 RDK Management
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
*/
#define _POSIX_C_SOURCE 200809L
#include "vl_generic.h"
#include "../dispatcher/include/vl_common.h"
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct component_route {
    const char *name;
    uint32_t magic;
    const char *selector;
};

static const struct component_route routes[] = {
    {"fwupgrade",   FWUPGRADE_VL_MAGIC,   "--fwupgrade-api"}
};

static void usage(const char *program)
{
    printf("Usage: %s --component=NAME --socket=PATH "
           "(--api=NAME [--FIELD=VALUE ...] [--json=JSON] | --list-apis) "
           "[--timeout=SECONDS]\n"
           "Components: fwupgrade.\n"
           "Magic and API selector are resolved internally.\n"
           "--timeout=SECONDS (1-300, default 10) bounds connect and response waits;\n"
           "raise it for long firmware operations such as download or install.\n"
           "Exit: 0 success, 1 HAL/transport failure, 2 invalid request.\n",
           program);
}

static int token(const char *s)
{
    return *s && !strpbrk(s, " \t\r\n");
}

static int append(unsigned char *request, size_t *used, const char *s)
{
    size_t length = strlen(s);
    if (!token(s) || *used + length + 2 > VL_MAX_PAYLOAD)
        return -1;
    if (*used > 1)
        request[(*used)++] = ' ';
    memcpy(request + *used, s, length + 1);
    *used += length;
    return 0;
}



/* PUBLIC_INTERFACE */
/** Forward one request using explicit endpoint, protocol and server selector. */
int main(int argc, char **argv)
{
    const char *path = NULL, *component_name = NULL, *selector = NULL;
    const char *api_name = NULL, *json = NULL, *timeout_arg = NULL;
    const struct component_route *route = NULL;
    struct { const char *name; const char **value; } options[] = {
        {"--socket", &path},
        {"--component", &component_name},
        {"--api", &api_name},
        {"--json", &json},
        {"--timeout", &timeout_arg}
    };
    unsigned char request[VL_MAX_PAYLOAD] = {VL_REQ_HAL, 0};
    unsigned char response[VL_MAX_PAYLOAD];
    size_t used = 1, j;
    uint32_t size, magic;

    int i, fd, listing = 0, fields = 0;
    for (i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--help")) {
            usage(argv[0]);
            return 0;
        }
        for (j = 0; j < sizeof(options) / sizeof(options[0]); ++j) {
            size_t n = strlen(options[j].name);
            const char *value;
            if (strncmp(argv[i], options[j].name, n) ||
                (argv[i][n] && argv[i][n] != '='))
                continue;
            if (*options[j].value) {
                fprintf(stderr, "Duplicate routing/API/JSON option\n");
                return 2;
            }
            if (argv[i][n] == '=')
                value = argv[i] + n + 1;
            else if (++i < argc)
                value = argv[i];
            else {
                fprintf(stderr, "Option requires a value\n");
                return 2;
            }
            if (options[j].value != &json &&
                (!*value || !strncmp(value, "--", 2))) {
                fprintf(stderr, "Option requires a nonempty value\n");
                return 2;
            }
            *options[j].value = value;
            break;
        }
        if (j < sizeof(options) / sizeof(options[0]))
            continue;
        if (!strcmp(argv[i], "--magic") ||
            !strncmp(argv[i], "--magic=", sizeof("--magic=") - 1) ||
            !strcmp(argv[i], "--api-option") ||
            !strncmp(argv[i], "--api-option=", sizeof("--api-option=") - 1)) {
            fprintf(stderr,
                    "Use --component; --magic and --api-option are no longer supported\n");
            return 2;
        }
        if (!strcmp(argv[i], "--list-apis")) {
            if (listing++) {
                fprintf(stderr, "Duplicate --list-apis\n");
                return 2;
            }
            continue;
        }
        if (append(request, &used, argv[i]) < 0) {
            fprintf(stderr, "Command arguments must be nonempty tokens without whitespace and fit the request\n");
            return 2;
        }
        fields = 1;
    }
    if (!path || !component_name ||
        (listing ? (api_name || json || fields) : !api_name) ||
        (api_name && !token(api_name)) || (json && fields)) {
        usage(argv[0]);
        return 2;
    }

    for (j = 0; j < sizeof(routes) / sizeof(routes[0]); ++j) {
        if (!strcmp(component_name, routes[j].name)) {
            route = &routes[j];
            break;
        }
    }

    if (!route) {
        fprintf(stderr, "Unknown component: %s\n", component_name);
        return 2;
    }

    magic = route->magic;
    selector = route->selector;
    if (fields) {
        const char *cursor = (const char *)request + 1;
        size_t n = strlen(selector);
        while (*cursor) {
            if (!strncmp(cursor, selector, n) &&
                (!cursor[n] || cursor[n] == '=' || cursor[n] == ' ')) {
                fprintf(stderr, "Use --api, not the wire API selector\n");
                return 2;
            }
            cursor = strchr(cursor, ' ');
            if (!cursor)
                break;
            ++cursor;
        }
    }
    if (json) {
        int length = snprintf((char *)request + 1, sizeof(request) - 1,
                              "%s\n%s", api_name, json);
        if (length < 0 || (size_t)length >= sizeof(request) - 1) {
            fprintf(stderr, "JSON request too large\n");
            return 2;
        }
        request[0] = VL_REQ_HAL_JSON;
        used = (size_t)length + 1;
    } else if (listing) {
        if (append(request, &used, "--list-apis") < 0)
            return 2;
    } else if (append(request, &used, selector) < 0 ||
               append(request, &used, api_name) < 0) {
        fprintf(stderr, "Request too large\n");
        return 2;
    }
    if (timeout_arg) {
        char *end = NULL;
        long seconds;
        errno = 0;
        seconds = strtol(timeout_arg, &end, 10);
        if (errno || end == timeout_arg || *end ||
            seconds < VL_MIN_TIMEOUT_MS / 1000 || seconds > VL_MAX_TIMEOUT_MS / 1000 ||
            vl_set_timeout_ms((int)(seconds * 1000)) < 0) {
            fprintf(stderr, "--timeout must be an integer number of seconds from %d to %d\n",
                    VL_MIN_TIMEOUT_MS / 1000, VL_MAX_TIMEOUT_MS / 1000);
            return 2;
        }
    }
    fd = vl_connect(path);
    if (fd < 0) {
        perror("Connect to VL");
        return 1;
    }
    if (vl_send_frame(fd, magic, VL_MSG_REQUEST, request,
                              (uint32_t)used + 1) < 0) {
        perror("VL request");
        close(fd);
        return 1;
    }
    if (vl_recv_frame(fd, magic, VL_MSG_RESPONSE, response,
                              sizeof(response), &size) < 0) {
        perror("VL exchange");
        close(fd);
        return 1;
    }
    close(fd);
    if (size < 2 || response[size - 1] != '\0' ||
        memchr(response + 1, '\0', size - 2) ||
        response[0] > VL_HAL_ERROR) {
        fprintf(stderr, "Invalid server response\n");
        return 1;
    }
    /* Display response, excluding the wire status byte and terminating NUL. */
    printf("Response received (%u bytes)\n", (unsigned int)size);
    if (size > 2) {
        printf("\n=== RESPONSE ===\n");
        fwrite(response + 1, 1, size - 2, stdout);
        printf("\n=== END ===\n\n");
    }
    if (response[0] == VL_INVALID_REQUEST)
        return 2;
    return response[0] == VL_OK ? 0 : 1;
}
