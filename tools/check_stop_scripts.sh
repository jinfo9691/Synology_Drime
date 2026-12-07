#!/bin/bash
# Syntax check and functional test of the rclone cleanup in the lifecycle
# scripts. Run inside WSL:
#   bash tools/check_stop_scripts.sh
set -u

SCRIPTS="/mnt/d/PWA/Synology_Drime/packaging/scripts"
FAILED=0

echo "== syntax =="
for f in prestop postuninst start-stop-status postinst preinst upgrade postcheck; do
    if bash -n "$SCRIPTS/$f"; then
        echo "  [OK  ] $f"
    else
        echo "  [FAIL] $f"
        FAILED=$((FAILED + 1))
    fi
done

echo
echo "== functional: does prestop really kill the rclone processes? =="

# Pretend to be DSM: the package lives in a writable place.
TESTROOT="/tmp/drimesync-stop-test"
rm -rf "$TESTROOT"
mkdir -p "$TESTROOT/target/bin" "$TESTROOT/var/run" "$TESTROOT/var/rclone"
export SYNOPKG_PKGDEST="$TESTROOT/target"
export SYNOPKG_PKGVAR="$TESTROOT/var"

# Start a stand-in that looks exactly like our rclone on the command line.
cat > "$TESTROOT/fake_rclone.sh" <<EOF
#!/bin/bash
exec -a "${SYNOPKG_PKGDEST}/bin/rclone-linux-amd64 --config ${SYNOPKG_PKGVAR}/rclone/rclone.conf copy /volume1/photos drime-job-1:Backup" sleep 300
EOF
chmod +x "$TESTROOT/fake_rclone.sh"
"$TESTROOT/fake_rclone.sh" &
FAKE=$!
sleep 1

# And one that does NOT belong to us - it must survive.
cat > "$TESTROOT/other_rclone.sh" <<'EOF'
#!/bin/bash
exec -a "/var/packages/OtherPackage/target/bin/rclone-linux-amd64 copy /data drime:backup" sleep 300
EOF
chmod +x "$TESTROOT/other_rclone.sh"
"$TESTROOT/other_rclone.sh" &
OTHER=$!
sleep 1

echo "  before: fake=$FAKE other=$OTHER"
if kill -0 "$FAKE" 2>/dev/null; then
    echo "  [OK  ] the stand-in rclone is running"
else
    echo "  [FAIL] the stand-in rclone never started"
    FAILED=$((FAILED + 1))
fi

sh "$SCRIPTS/prestop"

sleep 1
if kill -0 "$FAKE" 2>/dev/null; then
    echo "  [FAIL] our rclone survived the stop"
    kill -9 "$FAKE" 2>/dev/null
    FAILED=$((FAILED + 1))
else
    echo "  [OK  ] our rclone was terminated"
fi
if kill -0 "$OTHER" 2>/dev/null; then
    echo "  [OK  ] the rclone of another package was left alone"
else
    echo "  [FAIL] we killed a process that is not ours"
    FAILED=$((FAILED + 1))
fi

kill -9 "$OTHER" 2>/dev/null
rm -rf "$TESTROOT"

# ---------------------------------------------------------------------------
# The same has to work for "postuninst" (the uninstall path) and for the
# "stop" action of the package.
# ---------------------------------------------------------------------------
echo
echo "== functional: postuninst and start-stop-status stop =="

for MODE in postuninst stop; do
    TESTROOT="/tmp/drimesync-stop-test"
    rm -rf "$TESTROOT"
    mkdir -p "$TESTROOT/target/bin" "$TESTROOT/var/run" "$TESTROOT/var/rclone"
    export SYNOPKG_PKGDEST="$TESTROOT/target"
    export SYNOPKG_PKGVAR="$TESTROOT/var"

    cat > "$TESTROOT/fake_rclone.sh" <<EOF
#!/bin/bash
exec -a "${SYNOPKG_PKGDEST}/bin/rclone-linux-amd64 --config ${SYNOPKG_PKGVAR}/rclone/rclone.conf copy /volume1/photos drime-job-1:Backup" sleep 300
EOF
    chmod +x "$TESTROOT/fake_rclone.sh"
    "$TESTROOT/fake_rclone.sh" &
    FAKE=$!
    sleep 1

    if [ "$MODE" = "postuninst" ]; then
        sh "$SCRIPTS/postuninst" 1
    else
        sh "$SCRIPTS/start-stop-status" stop
    fi

    sleep 1
    if kill -0 "$FAKE" 2>/dev/null; then
        echo "  [FAIL] $MODE left the rclone process running"
        kill -9 "$FAKE" 2>/dev/null
        FAILED=$((FAILED + 1))
    else
        echo "  [OK  ] $MODE terminated the rclone process"
    fi
    rm -rf "$TESTROOT"
done

echo
if [ $FAILED -gt 0 ]; then
    echo "$FAILED check(s) failed."
    exit 1
fi
echo "All stop-script checks passed."
exit 0
