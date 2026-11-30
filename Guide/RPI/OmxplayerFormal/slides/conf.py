# sphinx-revealjs configuration for the seminar slides
project = "NetBSD 上の omxplayer 不定クラッシュを形式手法で調べる"
copyright = "2026"
author = ""

language = "ja"
extensions = ["sphinx_revealjs"]
exclude_patterns = ["_build"]

revealjs_static_path = ["_static"]
revealjs_style_theme = "white"
revealjs_css_files = ["custom.css"]
revealjs_script_conf = {
    "width": 1280,
    "height": 720,
    "hash": True,
    "slideNumber": "c/t",
    "transition": "none",
}
revealjs_script_plugins = [
    {"name": "RevealNotes", "src": "revealjs/plugin/notes/notes.js"},
]
pygments_style = "friendly"
