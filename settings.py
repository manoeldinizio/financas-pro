from __future__ import annotations

import os
import secrets

APP_VERSION = os.getenv('APP_VERSION', 'v54-testable')
SECRET_KEY = os.getenv('SECRET_KEY') or secrets.token_urlsafe(32)
REGISTRO_ABERTO = os.getenv('REGISTRO_ABERTO', '1').strip().lower() in {'1', 'true', 'yes', 'on'}
INVITE_CODE = os.getenv('INVITE_CODE', '').strip()
APP_BASE_URL = os.getenv('APP_BASE_URL', '').strip()

SMTP_HOST = os.getenv('SMTP_HOST', '').strip()
SMTP_PORT = int(os.getenv('SMTP_PORT', '587') or '587')
SMTP_USER = os.getenv('SMTP_USER', '').strip()
SMTP_PASS = os.getenv('SMTP_PASS', '')
SMTP_FROM = os.getenv('SMTP_FROM', SMTP_USER).strip()
SMTP_USE_SSL = os.getenv('SMTP_USE_SSL', '0').strip().lower() in {'1', 'true', 'yes', 'on'}

BACKUP_GDRIVE_CREDENTIALS = os.getenv('BACKUP_GDRIVE_CREDENTIALS', '').strip()
BACKUP_GDRIVE_FOLDER_ID = os.getenv('BACKUP_GDRIVE_FOLDER_ID', '').strip()

BRAPI_TOKEN = os.getenv('BRAPI_TOKEN', '').strip()
VAPID_PRIVATE_KEY = os.getenv('VAPID_PRIVATE_KEY', '').strip()
VAPID_PUBLIC_KEY = os.getenv('VAPID_PUBLIC_KEY', '').strip()
VAPID_CLAIMS_EMAIL = os.getenv('VAPID_CLAIMS_EMAIL', '').strip()

TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
TELEGRAM_WEBHOOK_SECRET = os.getenv('TELEGRAM_WEBHOOK_SECRET', '').strip()
