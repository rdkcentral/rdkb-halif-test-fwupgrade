# If not stated otherwise in this file or this component's LICENSE file the
# following copyright and licenses apply:
#
# Copyright 2026 RDK Management
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

AC_PREREQ([2.69])
AC_INIT([rdkb-halif-test-fwupgrade], [1.0])
AC_CONFIG_SRCDIR([dispatcher/src/fwupgradehal_apis.c])
AC_CONFIG_AUX_DIR([build-aux])
AM_INIT_AUTOMAKE([foreign subdir-objects -Wall nostdinc])
AC_PROG_CC
AM_PROG_AR
AC_PROG_RANLIB
AC_PROG_INSTALL
AC_CHECK_TOOL([NM], [nm], [:])

CFLAGS="$CFLAGS -std=c11"
AC_MSG_CHECKING([for ISO C11 support])
AC_COMPILE_IFELSE([AC_LANG_SOURCE([[
#if !defined(__STDC_VERSION__) || __STDC_VERSION__ < 201112L
#error ISO C11 is required
#endif
_Static_assert(_Generic(1, int: 1, default: 0), "C11 required");
int main(void) { return 0; }
]])], [AC_MSG_RESULT([yes])],
    [AC_MSG_FAILURE([a compiler supporting -std=c11 is required])])

AC_ARG_VAR([FWUPGRADE_HAL_LIB], [BSP HAL file; takes precedence over FWUPGRADE_HAL_LIBRARY])
AC_ARG_VAR([FWUPGRADE_HAL_LIBRARY], [legacy BSP HAL file override])
AC_ARG_VAR([FWUPGRADE_HAL_INCLUDE_DIR], [directory containing BSP fwupgrade_hal.h])
AC_ARG_VAR([FWUPGRADE_HAL_DEFINITIONS], [server-only definitions, separated by semicolons, without -D])
AC_ARG_VAR([FWUPGRADE_HAL_EXTRA_LIBRARIES], [extra HAL dependencies, separated by semicolons])
AC_ARG_VAR([COMMON_LIB], [server libraries separated by semicolons; even empty disables automatic syscfg discovery])
AC_ARG_VAR([SYSCFG_LIBRARY], [standalone syscfg file override, used only when COMMON_LIB is unset])
AC_ARG_VAR([NM_TOOL], [target nm command, optionally with arguments; defaults to NM])

vts_quote () {
    printf '"%s"' "$(printf '%s' "[$]1" | sed 's/[[\\$`"]]/\\&/g')"
}
vts_absolute () {
    (cd "$(dirname "[$]1")" && printf '%s/%s\n' "$PWD" "$(basename "[$]1")")
}
vts_find_library () {
    for vts_name in "[$]@"; do
        for vts_ext in so a; do
            vts_file=$(eval "$CC $CFLAGS $CPPFLAGS $LDFLAGS -print-file-name=lib$vts_name.$vts_ext" 2>/dev/null)
            if test -f "$vts_file"; then
                vts_absolute "$vts_file"
                return 0
            fi
        done
    done
    return 1
}
vts_find_header () {
    vts_header=[$]1
    shift
    for vts_suffix in "" "[$]@"; do
        vts_include=${vts_suffix:+$vts_suffix/}$vts_header
        vts_path=$(
            printf '#include <%s>\n' "$vts_include" |
                eval "$CC $CPPFLAGS $CFLAGS -E -x c -" 2>/dev/null |
                sed -n 's/^# [[0-9]][[0-9]]* "\(.*\)".*/\1/p' |
                while IFS= read -r vts_marker; do
                    case "$vts_marker" in
                        */"$vts_header")
                            if test -f "$vts_marker"; then
                                vts_absolute "$vts_marker"
                                break
                            fi ;;
                    esac
                done
        )
        if test -n "$vts_path"; then
            dirname "$vts_path"
            return 0
        fi
    done
    return 1
}
vts_definitions () (
    IFS=';'
    set -f
    for vts_item in [$]1; do
        test -z "$vts_item" || { vts_quote "-D$vts_item"; printf ' '; }
    done
)
vts_libraries () (
    IFS=';'
    set -f
    for vts_item in [$]1; do
        test -n "$vts_item" || continue
        case "$vts_item" in
            -*) ;;
            */*|*.a|*.so|*.so.*)
                vts_item=$(vts_absolute "$vts_item") || exit 1 ;;
            *) vts_item="-l$vts_item" ;;
        esac
        vts_quote "$vts_item"
        printf ' '
    done
)

test -n "$FWUPGRADE_HAL_INCLUDE_DIR" ||
    FWUPGRADE_HAL_INCLUDE_DIR=$(vts_find_header fwupgrade_hal.h fwupgrade rdk hal ccsp)
test -n "$FWUPGRADE_HAL_LIB" || FWUPGRADE_HAL_LIB=$FWUPGRADE_HAL_LIBRARY
test -n "$FWUPGRADE_HAL_LIB" ||
    FWUPGRADE_HAL_LIB=$(vts_find_library fw_upgrade fwupgrade_hal hal_fwupgrade)
AS_IF([test ! -f "$FWUPGRADE_HAL_INCLUDE_DIR/fwupgrade_hal.h" ||
       test ! -f "$FWUPGRADE_HAL_LIB"],
    [AC_MSG_ERROR([FwUpgrade requires a BSP HAL: set FWUPGRADE_HAL_LIB and FWUPGRADE_HAL_INCLUDE_DIR, or supply toolchain search paths])])
FWUPGRADE_HAL_LIB=$(vts_absolute "$FWUPGRADE_HAL_LIB")
FWUPGRADE_HAL_INCLUDE_DIR=$(cd "$FWUPGRADE_HAL_INCLUDE_DIR" && pwd)
FWUPGRADE_HAL_CPPFLAGS="-I$(vts_quote "$FWUPGRADE_HAL_INCLUDE_DIR")"
FWUPGRADE_HAL_LIBS="$(vts_quote "$FWUPGRADE_HAL_LIB") $(vts_libraries "$COMMON_LIB") $(vts_libraries "$FWUPGRADE_HAL_EXTRA_LIBRARIES")"
FWUPGRADE_SERVER_DEFINITIONS=$(vts_definitions "$FWUPGRADE_HAL_DEFINITIONS")

# Do not assign a default to COMMON_LIB. Explicitly empty remains authoritative,
# including on a later configure invocation with a previously discovered syscfg.
AS_IF([test "${COMMON_LIB+set}" != set], [
    test -n "$SYSCFG_LIBRARY" || SYSCFG_LIBRARY=$(vts_find_library syscfg)
    AS_IF([test -n "$SYSCFG_LIBRARY"], [
        AS_IF([test ! -f "$SYSCFG_LIBRARY"],
            [AC_MSG_ERROR([SYSCFG_LIBRARY must name an existing BSP library])])
        SYSCFG_LIBRARY=$(vts_absolute "$SYSCFG_LIBRARY")
        FWUPGRADE_HAL_LIBS="$FWUPGRADE_HAL_LIBS $(vts_quote "$SYSCFG_LIBRARY")"
    ])
])

# Inspect the selected HAL, never run firmware or any target executable.
test -n "$NM_TOOL" || NM_TOOL=$NM
AS_IF([test -z "$NM_TOOL" || test "$NM_TOOL" = :],
    [AC_MSG_ERROR([firmware HAL export validation requires NM_TOOL or NM])])
vts_library_arg=$(vts_quote "$FWUPGRADE_HAL_LIB")
# GNU nm -D succeeds without listing any symbol for a static archive (it has no
# dynamic symbol table), so the -g fallback would never run. Use -g for .a inputs.
case "$FWUPGRADE_HAL_LIB" in
    *.a) vts_nm_flags="-g" ;;
    *) vts_nm_flags="-D" ;;
esac
vts_exports=$(eval "$NM_TOOL $vts_nm_flags --defined-only $vts_library_arg" 2>/dev/null) ||
    vts_exports=$(eval "$NM_TOOL -g --defined-only $vts_library_arg" 2>/dev/null) ||
    AC_MSG_ERROR([cannot inspect BSP firmware HAL exports with NM_TOOL])
vts_export_names=$(printf '%s\n' "$vts_exports" | awk '{print $NF}' | sed 's/@.*//')
for vts_api in set_download_url get_download_url set_download_interface \
        get_download_interface download get_download_status reboot_ready \
        download_reboot_now update_and_factoryreset download_install; do
    vts_symbol=fwupgrade_hal_$vts_api
    printf '%s\n' "$vts_export_names" | grep -F -x -e "$vts_symbol" >/dev/null ||
        AC_MSG_ERROR([$FWUPGRADE_HAL_LIB does not export $vts_symbol])
done

AC_SUBST([FWUPGRADE_HAL_CPPFLAGS])
AC_SUBST([FWUPGRADE_HAL_LIBS])
AC_SUBST([FWUPGRADE_SERVER_DEFINITIONS])
AC_CONFIG_FILES([Makefile])
AC_OUTPUT
