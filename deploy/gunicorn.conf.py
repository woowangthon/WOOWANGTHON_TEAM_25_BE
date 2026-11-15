"""One private API listener; Django verifies proxy headers before trusting them."""

bind = "0.0.0.0:8000"
workers = 2
threads = 1
worker_class = "sync"
timeout = 120
graceful_timeout = 30
keepalive = 2
backlog = 64
max_requests = 1000
max_requests_jitter = 100
worker_tmp_dir = "/tmp"
limit_request_line = 4094
limit_request_fields = 40
limit_request_field_size = 8190
forwarded_allow_ips = ""
secure_scheme_headers = {}
accesslog = "-"
errorlog = "-"
loglevel = "info"
# No query strings, bodies, passwords, Authorization or Cookie headers.
access_log_format = '%(h)s %(m)s %(U)s %(s)s %(L)s'
capture_output = False
