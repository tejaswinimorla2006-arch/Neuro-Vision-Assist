import socket
import subprocess

SINK = "bluez_sink.3A_A3_5F_D3_CE_99.a2dp_sink"

player = subprocess.Popen([
    "pacat", "--playback", "--raw",
    "--format=s16le", "--rate=16000",
    "--channels=1", "--device=" + SINK
], stdin=subprocess.PIPE)

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind(("0.0.0.0", 5005))

print("Receiving audio from Windows... Speak now!")

count = 0
try:
    while True:
        data, address = sock.recvfrom(8192)
        count += 1
        if count == 1:
            print("FIRST AUDIO PACKET RECEIVED FROM:", address)
        player.stdin.write(data)
        player.stdin.flush()
except KeyboardInterrupt:
    pass
finally:
    sock.close()
    player.terminate()
