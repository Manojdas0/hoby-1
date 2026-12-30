from config import settings
from database.connection import ensure_indexes
from web import app

if __name__ == "__main__":
    settings.validate("web")
    ensure_indexes()
    app.run(host="0.0.0.0", port=settings.port)
