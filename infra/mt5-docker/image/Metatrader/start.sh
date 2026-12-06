#!/bin/bash

# Mirror all stdout/stderr to /config/start.log
mkdir -p /config
exec > >(tee -a /config/start.log) 2>&1
echo "===== boot $(date -Iseconds) ====="

# Configuration variables
mt5file='/config/.wine/drive_c/Program Files/MetaTrader 5/terminal64.exe'
WINEPREFIX='/config/.wine'
WINEDEBUG='-all'
wine_executable="wine"
mt5server_port="8001"
MT5_CMD_OPTIONS="/portable" 
mono_url="https://dl.winehq.org/wine/wine-mono/10.3.0/wine-mono-10.3.0-x86.msi"
python_url="https://www.python.org/ftp/python/3.9.13/python-3.9.13-amd64.exe"
mt5setup_url="https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe"

show_message() { echo $1; }

# 1. Mono
if [ ! -e "/config/.wine/drive_c/windows/mono" ]; then
    show_message "[1/7] Installing Mono..."
    mkdir -p /config/.wine/drive_c
    curl -L -o /config/.wine/drive_c/mono.msi $mono_url
    WINEDLLOVERRIDES=mscoree=d $wine_executable msiexec /i /config/.wine/drive_c/mono.msi /qn
    rm /config/.wine/drive_c/mono.msi
fi

# 2 & 3. MT5
if [ ! -e "$mt5file" ]; then
    show_message "[2/7] Installing MT5..."
    $wine_executable reg add "HKEY_CURRENT_USER\\Software\\Wine" /v Version /t REG_SZ /d "win10" /f
    curl --retry 5 --retry-delay 10 -fsSL -o /config/.wine/drive_c/mt5setup.exe "$mt5setup_url"
    $wine_executable "/config/.wine/drive_c/mt5setup.exe" "/auto" &
    wait $! || true
    pkill -f terminal64.exe || true
    sleep 5
    rm -f /config/.wine/drive_c/mt5setup.exe
fi

# 4. Run MT5 (with /portable)
if [ -e "$mt5file" ]; then
    show_message "[4/7] Running MT5 in PORTABLE mode..."
    $wine_executable "C:\\Program Files\\MetaTrader 5\\terminal64.exe" /portable &
fi

# 5. Python in Wine (x64)
if ! $wine_executable python --version 2>/dev/null; then
    show_message "[5/7] Installing Python x64 in Wine..."
    curl -L $python_url -o /tmp/python-installer.exe
    $wine_executable /tmp/python-installer.exe /quiet InstallAllUsers=1 PrependPath=1
    rm /tmp/python-installer.exe
fi

# 6. Libs in Wine
show_message "[6/7] Installing Python libraries in Wine..."
# Install the NEWEST MetaTrader5 package so that timeouts work and nothing hangs
$wine_executable python -m pip install --no-cache-dir --upgrade pip
$wine_executable python -m pip install --no-cache-dir "rpyc==5.2.3" "plumbum==1.7.0" "numpy<2" MetaTrader5 || true

# 7. Start RPyC Server
show_message "[7/7] Starting RPyC Server inside Wine on port $mt5server_port..."
$wine_executable python -c "
import rpyc
from rpyc.utils.classic import SlaveService
from rpyc.utils.server import ThreadedServer
import logging
logging.basicConfig(level=logging.DEBUG)
print('Starting RPyC server on 0.0.0.0:$mt5server_port...')
server = ThreadedServer(SlaveService, port=$mt5server_port, hostname='0.0.0.0', reuse_addr=True)
server.start()
" &

# Wait for readiness
for i in $(seq 1 30); do
    if ss -tuln | grep ":$mt5server_port" > /dev/null; then
        show_message "[7/7] MT5 DIRECT SERVER IS READY."
        break
    fi
    sleep 2
done

wait
