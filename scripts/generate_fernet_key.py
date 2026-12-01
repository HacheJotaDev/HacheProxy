#!/usr/bin/env python3
"""Genera una clave Fernet para DATA_ENCRYPTION_KEY y un token para el IPN path."""
from cryptography.fernet import Fernet
import secrets

print("DATA_ENCRYPTION_KEY=" + Fernet.generate_key().decode())
print("NOWPAYMENTS_IPN_PATH_TOKEN=" + secrets.token_urlsafe(24))
