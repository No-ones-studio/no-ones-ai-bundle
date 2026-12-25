#!/bin/sh
# Installs uv 0.11.23 if missing, then notostack, then runs notostack doctor and offers notostack install.
# Run from a clone it installs the clone. Fetched on its own it installs the release named below.
set -eu

UV_VERSION=0.11.23
UV_INSTALLER_URL=https://astral.sh/uv/0.11.23/install.sh
UV_INSTALLER_SHA256=f2217f2fe451df47895a580143e2707b59c995186b47dfaa2e92b1aedf0dc764
LOCAL_BIN="$HOME/.local/bin"
RELEASE_TAG=v0.12.0
RELEASE_URL="https://github.com/No-ones-studio/no-ones-ai-bundle/archive/refs/tags/$RELEASE_TAG.tar.gz"

# Piped into sh, $0 is the shell, the current directory is not the source, and stdin is this script.
PIPED=1
if [ -f "$0" ] && grep -q "^UV_INSTALLER_SHA256=$UV_INSTALLER_SHA256" "$0"; then
    PIPED=0
    SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
fi
if [ -n "${NOTOSTACK_SOURCE:-}" ]; then
    SOURCE=$NOTOSTACK_SOURCE
elif [ "$PIPED" -eq 0 ] && grep -q '^name = "notostack"' "$SCRIPT_DIR/pyproject.toml" 2>/dev/null; then
    SOURCE=$SCRIPT_DIR
else
    SOURCE=$RELEASE_URL
fi

ASSUME_YES=0
DRY_RUN=0
UNINSTALL=0
SECRETS=default  # yes, no, or default: yes unless the path of the source cannot carry the extra

usage() {
    cat <<'EOF'
Usage: sh install.sh [--yes] [--dry-run] [--no-secrets] [--uninstall]

  --yes        skip the confirmation prompt
  --dry-run    print every action without performing any
  --no-secrets leave out the part that stores API keys in the keychain (keyring, keyrings.cryptfile)
  --uninstall  run notostack uninstall (everything the manifest records), then remove the tool
               (uv is left in place)

Without --yes, it then offers to run notostack install, which sets up your coding agents.
Outside a clone it installs the release it was published with. Set NOTOSTACK_SOURCE to install
from another directory.
EOF
}

say() {
    printf '%s\n' "$*"
}

die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

parse_args() {
    for arg in "$@"; do
        case "$arg" in
            --yes) ASSUME_YES=1 ;;
            --dry-run) DRY_RUN=1 ;;
            --uninstall) UNINSTALL=1 ;;
            --secrets) SECRETS=yes ;;
            --no-secrets) SECRETS=no ;;
            -h | --help) usage; exit 0 ;;
            *) die "unknown option: $arg" ;;
        esac
    done
}

find_uv() {
    if command -v uv >/dev/null 2>&1; then
        command -v uv
    elif [ -x "$LOCAL_BIN/uv" ]; then
        printf '%s\n' "$LOCAL_BIN/uv"
    fi
}

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | cut -d ' ' -f 1
    else
        shasum -a 256 "$1" | cut -d ' ' -f 1
    fi
}

require_tools() {
    command -v curl >/dev/null 2>&1 || die "curl is required"
    command -v sha256sum >/dev/null 2>&1 || command -v shasum >/dev/null 2>&1 \
        || die "sha256sum or shasum is required"
}

# True when a person can answer: stdin is a terminal, or the script is piped and there is one behind it.
has_terminal() {
    if [ "$PIPED" -eq 1 ]; then
        (: </dev/tty) 2>/dev/null
    else
        [ -t 0 ]
    fi
}

ask() {
    printf '%s [y/N] ' "$1"
    answer=""
    if [ "$PIPED" -eq 0 ]; then
        read -r answer || answer=""
    elif has_terminal; then
        read -r answer </dev/tty || answer=""
    fi
    answer=$(printf '%s' "$answer" | tr '[:upper:]' '[:lower:]')
    case "$answer" in
        y | yes) return 0 ;;
        *) return 1 ;;
    esac
}

path_hint() {
    say "Add uv and notostack to your PATH by adding this line to your shell profile:"
    say "  export PATH=\"$LOCAL_BIN:\$PATH\""
}

install_uv() {
    tmp_dir=$(mktemp -d)
    trap 'rm -rf "$tmp_dir"' EXIT
    installer="$tmp_dir/install.sh"
    curl -fsSL --proto '=https' --tlsv1.2 -o "$installer" "$UV_INSTALLER_URL" \
        || die "could not download the uv installer"
    actual=$(sha256_of "$installer")
    if [ "$actual" != "$UV_INSTALLER_SHA256" ]; then
        die "uv installer SHA-256 mismatch: expected $UV_INSTALLER_SHA256, got $actual"
    fi
    UV_NO_MODIFY_PATH=1 UV_INSTALL_DIR="$LOCAL_BIN" sh "$installer" \
        || die "uv installer failed"
}

# The tool requirement: with the pinned secrets extra (a PEP 508 file URL), or with --no-secrets the clone alone.
install_spec() {
    if [ "$SOURCE" = "$RELEASE_URL" ]; then
        extra=""
        [ "$SECRETS" = no ] || extra="[secrets]"
        printf 'notostack%s @ %s\n' "$extra" "$RELEASE_URL"
        return
    fi
    if [ "$SECRETS" = no ]; then
        printf '%s\n' "$SOURCE"
        return
    fi
    case "$SOURCE" in
        *[%#?]*)
            [ "$SECRETS" = default ] || die "--secrets cannot use a source path containing %, # or ?: $SOURCE"
            printf '%s\n' "$SOURCE"
            return ;;
    esac
    printf 'notostack[secrets] @ file://%s\n' "$(printf '%s' "$SOURCE" | sed 's/ /%20/g')"
}

plan_install() {
    if command -v uv >/dev/null 2>&1; then
        uv_step="uv is already on PATH; leave it unchanged"
    elif [ -x "$LOCAL_BIN/uv" ]; then
        uv_step="uv found at $LOCAL_BIN/uv but not on PATH; use it, do not reinstall"
    else
        uv_step="install uv $UV_VERSION from $UV_INSTALLER_URL (SHA-256 verified) into $LOCAL_BIN"
    fi
    say "Plan:"
    say "  1. $uv_step"
    say "  2. uv tool install --force \"$(install_spec)\""
    say "  3. run notostack doctor"
    if [ "$ASSUME_YES" -eq 0 ]; then
        say "  4. offer to run notostack install, which sets up your coding agents (it shows its own plan and asks)"
    fi
    say "Steps 1 to 3 do not edit ~/.claude or any other agent's files. To look first: notostack install --dry-run"
    say "Network: with uv $UV_VERSION, step 2 uses uv's built-in build backend and downloads nothing for the build."
    if [ "$SOURCE" = "$RELEASE_URL" ]; then
        say "         It downloads notostack $RELEASE_TAG from GitHub (HTTPS and the tag, no checksum)."
    fi
    say "         With another uv version, step 2 fetches uv_build==$UV_VERSION from PyPI (pinned by version, not hash)."
}

plan_uninstall() {
    say "Plan:"
    say "  1. notostack uninstall --yes (removes what the manifest records: the hook group, the CLAUDE.md block,"
    say "     the gateway; stored secrets are kept; skipped if the tool is not installed)"
    say "  2. uv tool uninstall notostack (if installed)"
    say "uv is left in place."
}

offer_setup() {
    if [ "$ASSUME_YES" -eq 0 ] && has_terminal && ask "Set up your coding agents now (notostack install)?"; then
        if [ "$PIPED" -eq 1 ]; then
            "$1" install </dev/tty && return 0
        else
            "$1" install && return 0
        fi
        say "notostack is installed, but the setup did not finish."
    fi
    say "next: notostack install --dry-run"
}

run_install() {
    if [ "$SOURCE" != "$RELEASE_URL" ] && [ ! -f "$SOURCE/pyproject.toml" ]; then
        die "no pyproject.toml in source directory: $SOURCE"
    fi
    uv=$(find_uv || true)
    if [ -z "$uv" ]; then
        require_tools
        install_uv
        uv="$LOCAL_BIN/uv"
        path_hint
    elif ! command -v uv >/dev/null 2>&1; then
        path_hint
    fi
    spec=$(install_spec)
    "$uv" tool install --force "$spec"
    tool_bin=$("$uv" tool dir --bin)
    say "Running notostack doctor:"
    if ! "$tool_bin/notostack" doctor; then
        die "notostack doctor reported FAIL"
    fi
    offer_setup "$tool_bin/notostack"
}

run_uninstall() {
    uv=$(find_uv || true)
    if [ -z "$uv" ]; then
        say "notostack is not installed (uv not found)."
        exit 0
    fi
    "$uv" --version >/dev/null 2>&1 || die "uv could not be executed: $uv"
    listing=$("$uv" tool list 2>&1 || true)
    if ! printf '%s\n' "$listing" | grep -q '^notostack '; then
        say "notostack is not installed."
        exit 0
    fi
    tool_bin=$("$uv" tool dir --bin 2>/dev/null || true)
    if [ -n "$tool_bin" ] && [ -x "$tool_bin/notostack" ]; then
        # First: the hook command points into the tool's own Python, so it must go before the tool does.
        "$tool_bin/notostack" uninstall --yes || die "notostack uninstall failed; the tool was left in place"
    fi
    "$uv" tool uninstall notostack
    say "notostack removed. uv was left in place."
}

main() {
    parse_args "$@"
    install_spec >/dev/null  # an error in it must end the script, which it cannot inside a plan line
    if [ "$UNINSTALL" -eq 1 ]; then
        plan_uninstall
    else
        plan_install
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        say "Dry run: nothing was changed."
        exit 0
    fi
    [ "$ASSUME_YES" -eq 1 ] || ask "Proceed?" || die "aborted; nothing was changed"
    if [ "$UNINSTALL" -eq 1 ]; then
        run_uninstall
    else
        run_install
    fi
}

main "$@"
