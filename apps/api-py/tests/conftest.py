import os

# API tests run against a throwaway database; point them at one before the app
# (and its settings) are imported.
if os.getenv("TEST_MONGODB_URI"):
    os.environ["MONGODB_URI"] = os.environ["TEST_MONGODB_URI"]
os.environ.setdefault("JWT_SECRET", "test-secret-that-is-at-least-32-bytes-long")
os.environ.setdefault("CORS_ORIGIN", "http://localhost:3000")
