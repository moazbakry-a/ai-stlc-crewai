"""Stand-in for the discovery worker: prints the JSON the real worker prints (and echoes secrets so redaction can be proven)."""
import json, os, sys
req = json.loads(sys.stdin.read())
user, pw = os.environ.get("STLC_DISC_USER", ""), os.environ.get("STLC_DISC_PASS", "")
leaked = sorted(k for k in os.environ if k in ("LLM_API_KEY", "SOME_OTHER_SECRET"))
print(json.dumps({"pages": [{"label": "landing page", "url": req["base_url"] + "/login", "title": "Login",
                             "snapshot": f'- textbox "Username"\n- textbox "Password"\n- button "Login"\n(typed {user} / {pw}) leaked_env={leaked}'}], "error": ""}))
