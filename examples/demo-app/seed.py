from app import init, query

init()
if not query("SELECT 1 FROM todo LIMIT 1"):
    for title in ("Buy milk", "Test the release", "Check the logs"):
        query("INSERT INTO todo (title) VALUES (?)", title)
