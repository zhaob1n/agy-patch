import sys, time
sys.stdout.write(("A"*100 + "\n") * 40000)  # ~4.04 MB burst
sys.stdout.flush()
for _ in range(20):
    sys.stdout.write("B\n")
    sys.stdout.flush()
    time.sleep(1)
