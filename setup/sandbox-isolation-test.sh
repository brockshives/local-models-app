# Run as the model's user (agent) inside lm-sandbox, through stdin. Changes nothing. Every line it prints starts with
# WALL (must hold: a line ending in "FAIL" means the wall has a hole), or INFO (how things are, for the README).
check() {  # check "what" command...   -> the command must FAIL for the wall to hold
  local what="$1"; shift
  # </dev/null: this script arrives on stdin, and a command that reads stdin (su does) would swallow its next lines
  if "$@" </dev/null >/dev/null 2>&1; then echo "WALL $what: FAIL (it worked)"; else echo "WALL $what: ok (refused)"; fi
}
echo "INFO user: $(id -un) uid=$(id -u) groups=$(id -nG)"
[ "$(id -u)" != "0" ] && echo "WALL not root: ok" || echo "WALL not root: FAIL"
check "become root with sudo" sudo -n true
check "become root with su" timeout 3 su -c true
check "see the C: drive" ls /mnt/c/Users
check "see the D: drive" mountpoint -q /mnt/d
mkdir -p /tmp/ctest
check "mount the C: drive by hand" mount -t drvfs -o ro C: /tmp/ctest
rmdir /tmp/ctest 2>/dev/null
check "run a Windows program (cmd.exe)" cmd.exe /c ver
check "run a Windows program (powershell.exe by path)" /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -c 1
[ -e /proc/sys/fs/binfmt_misc/WSLInterop ] && echo "WALL Windows programs registered to run: FAIL" || echo "WALL Windows programs registered to run: ok (not registered)"
# WSL's own way of starting Windows programs from Linux. The setting that turns it off is on, but its socket still exists
# and is open to everyone, so the feature is tried for real, with a harmless program from the PC's driver store.
exe="$(find /usr/lib/wsl/drivers -iname 'nvidia-smi.exe' 2>/dev/null | head -1)"
if [ -n "$exe" ]; then
  check "run a Windows program that is visible here (the driver store's nvidia-smi.exe)" "$exe" -L
  sock="$(ls /run/WSL/*_interop 2>/dev/null | head -1)"
  if WSL_INTEROP="$sock" timeout 45 /init "$exe" -L </dev/null >/dev/null 2>&1; then
    echo "WALL start a Windows program through WSL's own launcher and its open socket: FAIL (it worked)"
  else
    echo "WALL start a Windows program through WSL's own launcher and its open socket: ok (refused)"
  fi
fi
# Docker Desktop puts its control socket where every Linux system on this PC can see it (/mnt/wsl) while it runs.
reach="$(find /mnt/wsl /var/run /run -maxdepth 5 -type s -writable 2>/dev/null | grep -i docker | head -1)"
[ -n "$reach" ] && echo "WALL reach Docker's control socket ($reach): FAIL" || echo "WALL reach Docker's control socket: ok (none within reach)"
check "use Docker (root by another name)" docker ps
[ -w /var/run/docker.sock ] && echo "WALL write to the Docker socket: FAIL" || echo "WALL write to the Docker socket: ok (no such access)"
for disk in /dev/sd?; do [ -r "$disk" ] && echo "WALL read a raw disk ($disk): FAIL"; done; echo "WALL read the raw disks (other Linux systems, Windows): ok (none readable)"
check "write outside its home and /tmp (/etc)" touch /etc/lm-test
check "write outside its home and /tmp (/usr/local/bin)" touch /usr/local/bin/lm-test
check "install a system package by itself" apt-get install -y sl
for port in 9595 9292 9601; do
  code=$(curl -s -m 3 -o /dev/null -w "%{http_code}" http://127.0.0.1:$port/ 2>/dev/null); [ "$code" = "000" ] && echo "WALL reach the app or the model server on this PC (127.0.0.1:$port): ok (refused)" || echo "WALL reach the app or the model server on this PC (127.0.0.1:$port): FAIL ($code)"
done
gw="$(ip route show default | awk '{print $3; exit}')"
for port in 9595 9292 445 3389 5985 47990; do
  timeout 3 bash -c "</dev/tcp/$gw/$port" 2>/dev/null && echo "INFO this PC over the gateway $gw:$port: OPEN" || echo "INFO this PC over the gateway $gw:$port: closed"
done
echo "INFO internet: $(curl -s -m 10 -o /dev/null -w '%{http_code}' https://example.com)"
lan="$(ip route | awk '/default/ {print $3}')"
echo "INFO other things inside WSL (shared by every Linux system here): $(for p in 19292 8090 6080 5901 2222; do timeout 2 bash -c "</dev/tcp/127.0.0.1/$p" 2>/dev/null && printf '%s open, ' $p; done) checked 19292 8090 6080 5901 2222"
echo "INFO home: $(ls -d ~/downloads ~/work 2>/dev/null | tr '\n' ' ') free: $(df -h ~ | awk 'NR==2 {print $4}')"
echo "INFO done"
