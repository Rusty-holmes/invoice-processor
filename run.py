"""Start the app and open the browser:  python run.py"""
import threading, webbrowser
import uvicorn
threading.Timer(1.5, lambda: webbrowser.open("http://localhost:8000")).start()
uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
