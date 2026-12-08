#!/bin/sh
# The STUN suite. It builds the image from the working tree, starts it the way
# babble-configs' webstack/compose.yaml starts its stunserver service
# (--stun-only, an external address, port 3478), and asks it what a WebRTC
# client's ICE agent asks: a STUN Binding request over UDP. It also checks that
# TURN stays off, since webstack publishes the port to the internet and runs
# no relay. A second container with TURN on is the control that shows the TURN
# check can tell the two apart.
#
#   test/stun.sh
#
# Each check prints a line. The last line is the count a pull request's proof
# line quotes: "stun N passed, M failed". The script exits 1 if anything
# failed. It needs docker and python3, and removes everything it started.

# SC2329: the functions below are called through check, must and the traps,
# which ShellCheck cannot follow.
# shellcheck disable=SC2329

set -u
cd "$(dirname "$0")/.." || exit 1

IMAGE=violet:suite
run=stun-suite-$$
tmp=$(mktemp -d)
passed=0
failed=0

cleanup() {
    docker rm -f "$run-webstack" "$run-turn" >/dev/null 2>&1
    rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

finish() {
    echo "stun $passed passed, $failed failed"
    [ "$failed" -eq 0 ] && exit 0
    exit 1
}
pass() { passed=$((passed + 1)); echo "ok   $1"; }
fail() { failed=$((failed + 1)); echo "FAIL $1"; }
# A check: counted whether it passes or fails.
check() {
    description=$1
    shift
    if "$@"; then pass "$description"; else fail "$description"; fi
}
# A step the checks need: counted only if it fails, which ends the run.
must() {
    description=$1
    shift
    "$@" || { fail "$description"; finish; }
}

# The Dockerfile copies the working tree in and builds libjuice from
# deps/libjuice, so the submodule has to be there.
submodule_present() {
    [ -f deps/libjuice/CMakeLists.txt ] && return 0
    echo "deps/libjuice is empty: run git submodule update --init --recursive"
    return 1
}

build() {
    docker build -t "$IMAGE" . >"$tmp/build.log" 2>&1 && return 0
    cat "$tmp/build.log"
    return 1
}

# Started with the container port published on a free loopback port, so a STUN
# or TURN server already on 3478 here does not matter.
start() {
    name=$1
    shift
    docker run -d --name "$name" -p 127.0.0.1::3478/udp "$IMAGE" "$@" >/dev/null
}
host_port() { docker port "$1" 3478/udp | sed -n '1s/.*://p'; }

probe() { python3 test/stun-probe.py "$@"; }

# The first request can go before violet has bound its socket, so it gets a
# few tries.
answers_binding() {
    for _ in $(seq 5); do
        probe binding 127.0.0.1 "$1" && return 0
        sleep 1
    done
    docker logs "$run-webstack" 2>&1 | tail -20
    return 1
}

still_running() {
    [ "$(docker inspect -f '{{.State.Status}}' "$1")" = running ] && return 0
    docker logs "$1" 2>&1 | tail -20
    return 1
}

no_errors_logged() {
    docker logs "$1" >"$tmp/$1.log" 2>&1
    ! grep -E 'ERROR|FATAL' "$tmp/$1.log"
}

must "deps/libjuice is checked out" submodule_present
must "the image builds" build

# webstack's command, with a documentation address (RFC 5737) in place of the
# web node's public one.
must "it starts as webstack starts it" start "$run-webstack" \
    --stun-only --external=203.0.113.10 --port=3478
port=$(host_port "$run-webstack")
must "its UDP port is published" [ -n "$port" ]

check "it answers a STUN Binding request over UDP" answers_binding "$port"
check "TURN is off: an Allocate request gets 400" probe allocate 127.0.0.1 "$port" 400
check "it is still running" still_running "$run-webstack"
check "it logs no errors" no_errors_logged "$run-webstack"

# The control: TURN on, so the same Allocate is asked for credentials. Were
# the request malformed, libjuice would answer 400 here too, and the check
# above would pass for the wrong reason.
must "it starts with TURN on, for the control" start "$run-turn" \
    --credentials=suite:suite --port=3478
turn_port=$(host_port "$run-turn")
must "the control's UDP port is published" [ -n "$turn_port" ]
must "the control answers" probe binding 127.0.0.1 "$turn_port"
check "control: with TURN on, the same Allocate gets 401" \
    probe allocate 127.0.0.1 "$turn_port" 401

finish
