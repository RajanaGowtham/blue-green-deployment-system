import os
import subprocess
import sys

# Write startup scripts
blue_cmd = [
    sys.executable,
    "-c",
    "import os; os.environ['APP_ENV']='blue'; os.environ['APP_VERSION']='1.0.0'; os.environ['PORT']='8001'; from app.app import create_app; app = create_app(); app.run(host='0.0.0.0', port=8001)"
]

green_cmd = [
    sys.executable,
    "-c",
    "import os; os.environ['APP_ENV']='green'; os.environ['APP_VERSION']='2.0.0'; os.environ['PORT']='8002'; from app.app import create_app; app = create_app(); app.run(host='0.0.0.0', port=8002)"
]

p_blue = subprocess.Popen(blue_cmd, stdout=open("blue.log", "w"), stderr=subprocess.STDOUT)
p_green = subprocess.Popen(green_cmd, stdout=open("green.log", "w"), stderr=subprocess.STDOUT)

with open("app.pids", "w") as f:
    f.write(f"{p_blue.pid}\n{p_green.pid}\n")

print(f"Blue started (PID {p_blue.pid}) on port 8001")
print(f"Green started (PID {p_green.pid}) on port 8002")
