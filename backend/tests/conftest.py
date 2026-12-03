"""Pytest configuration: provide standalone test settings before app import."""
import os

os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-0123456789")
os.environ.setdefault("DATABASE_URL", "postgresql://lab:lab@localhost:5432/lab")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("SEED_DEMO", "false")
os.environ.setdefault("DEMO_PASSWORD", "Local-mattress-2026!")
