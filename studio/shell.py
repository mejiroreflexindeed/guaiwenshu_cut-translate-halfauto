"""The desktop window: the system's WebView2 showing the local interface. Files dropped on it arrive with their
real paths, which a page in an ordinary browser is not allowed to see."""

from __future__ import annotations

import json

from . import __version__


def run(url: str) -> None:
    import webview
    from webview.dom import DOMEventHandler

    window = webview.create_window(f"烤肉工作台 {__version__}", url, width=1480, height=920, min_size=(1100, 700), background_color="#15171c", text_select=True)

    def on_drop(event: dict) -> None:
        files = (event.get("dataTransfer") or {}).get("files") or []
        found = [item.get("pywebviewFullPath") for item in files if item.get("pywebviewFullPath")]
        if found:
            window.evaluate_js(f"window.dispatchEvent(new CustomEvent('roast-drop', {{detail: {json.dumps(found, ensure_ascii=False)}}}))")

    def bind() -> None:
        window.dom.document.events.dragover += DOMEventHandler(lambda _event: None, True, True)
        window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)

    def on_loaded() -> None:
        try:
            bind()
        except Exception:  # noqa: BLE001 - dropping files is a convenience; the "choose a file" button always works
            pass
    window.events.loaded += on_loaded
    webview.start()
