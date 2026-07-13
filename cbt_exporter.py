#!/usr/bin/env python3
"""
Custom Prometheus exporter for CBT application container health.
Runs on the host (not in Docker), exposes metrics on port 9101.

Node Exporter alone cannot see inside individual application containers,
so this exporter provides the application-level signal InfraAgent needs
for FM-01 detection: is the CBT container running, and is it actually
responding to HTTP requests.
"""
import subprocess
from http.server import HTTPServer, BaseHTTPRequestHandler

# Adjust this to match your CBT application's container name.
CBT_CONTAINER_NAME = "dtestlead-web-1"


def check_cbt_container():
    """Check if the CBT web container is running."""
    try:
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", CBT_CONTAINER_NAME],
            capture_output=True, text=True, timeout=5
        )
        return 1 if result.stdout.strip() == "true" else 0
    except Exception:
        return 0


def check_cbt_http():
    """Check if the CBT application responds on port 80."""
    try:
        result = subprocess.run(
            ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
             "--connect-timeout", "3", "http://localhost/"],
            capture_output=True, text=True, timeout=5
        )
        code = result.stdout.strip()
        return 1 if code in ["200", "302", "301"] else 0
    except Exception:
        return 0


class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/metrics":
            container_up = check_cbt_container()
            http_up = check_cbt_http()

            metrics = f"""# HELP cbt_container_running CBT web container running status
# TYPE cbt_container_running gauge
cbt_container_running {container_up}

# HELP cbt_http_up CBT application HTTP health check
# TYPE cbt_http_up gauge
cbt_http_up {http_up}

# HELP cbt_app_errors_total CBT application error counter (placeholder — see README)
# TYPE cbt_app_errors_total counter
cbt_app_errors_total 0
"""
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(metrics.encode())
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass  # Suppress access logs


if __name__ == "__main__":
    server = HTTPServer(("0.0.0.0", 9101), MetricsHandler)
    print("CBT exporter running on port 9101")
    server.serve_forever()
