"""Gunicorn-Konfiguration (Worker-Zahl per ENV WEB_CONCURRENCY übersteuerbar)."""
import os

bind = '0.0.0.0:8020'
workers = int(os.environ.get('WEB_CONCURRENCY', 2))
threads = 4
# Kursabsage und Warteliste verschicken Mails innerhalb des Requests
timeout = 120
graceful_timeout = 30
max_requests = 1000
max_requests_jitter = 100
worker_tmp_dir = '/dev/shm'
# Port 8020 ist nur lokal und über Traefik erreichbar
forwarded_allow_ips = '*'
accesslog = '-'
errorlog = '-'
access_log_format = '%({x-forwarded-for}i)s %(t)s "%(r)s" %(s)s %(b)s %(M)sms'
