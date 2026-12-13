"""Keep App Lab's tested MCU firmware active; the native station owns control."""
import signal

print('Buttons firmware companion ready; native station service owns motion and check-in.', flush=True)
while True:
    signal.pause()
