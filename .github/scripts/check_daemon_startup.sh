#!/bin/bash
# Run inside a fresh, disposable NewPat runtime image.
set -euo pipefail
pidfile=/run/newpat-dockerd.pid

# Simulate a previous daemon whose PID now belongs to this live shell.
printf '%s\n' "$$" > "$pidfile"
/usr/local/bin/newpat-engine ensure
pid=$(<"$pidfile")
[[ $pid != "$$" && /proc/$pid/exe -ef $(command -v dockerd) ]]

# Make only the first readiness probe fail, as during daemon startup. The
# helper must wait for this daemon and preserve its original PID file.
probe=$(mktemp -d /run/newpat-daemon-test.XXXXXX)
trap 'rm -rf -- "$probe"' EXIT
ln "$pidfile" "$probe/original.pid"
cat > "$probe/docker" <<'SH'
#!/bin/sh
rm -- "$0"
exit 1
SH
chmod +x "$probe/docker"
PATH="$probe:$PATH" /usr/local/bin/newpat-engine ensure
[[ ! -e $probe/docker && $pidfile -ef $probe/original.pid ]]

/usr/local/bin/newpat-engine ensure
[[ $(<"$pidfile") == "$pid" ]]
[[ $(docker info --format '{{.OSType}}') == linux ]]
docker compose version
test -s /etc/newpat-runtime.json
