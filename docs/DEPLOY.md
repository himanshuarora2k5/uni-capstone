# Putting the web app online for free (Render)

The hosted copy runs only the built-in demo application. It cannot run commands and it never connects out, so it is
safe to leave public. It cannot monitor anyone's own app (the recorder has to sit next to the app). Present from your
own computer (`python -m leastpriv ui`); treat the hosted link as a bonus.

Free Render web services (checked Sep 2026; confirm on the sign-up page): 512 MB memory, no card needed, sleep after
15 minutes without visitors, about a minute to wake up. Open the link two minutes before you present.

## Steps (about 10 minutes, once the code is on GitHub)

1. Go to render.com and sign up with your GitHub account.
2. Click New, then Blueprint (or Web Service if you prefer to fill the form).
3. Pick the repository. Render reads `render.yaml` from the repo root.
   If you used the form instead, enter: Runtime Python, Build command `pip install .`, Start command
   `python -m leastpriv ui --host 0.0.0.0 --demo-only --no-browser`, Instance type Free.
4. Click Apply / Create. Wait for the build to say Live. Render shows the address (https://....onrender.com).
5. Open it. You should see the same page as locally. Click through Record, Contract, Enforce, Evidence once.
6. Put the address in the paper, report and slides (replace the placeholder you use for the demo link).

## If it fails

- Build error mentioning Python: in the service's Environment tab set `PYTHON_VERSION` to `3.12.7`.
- Page opens but buttons do nothing: open the browser console (F12) and send the red error text.
- "Commands are switched off": expected on the hosted copy.

Alternatives with the same code: any host that can run `python -m leastpriv ui --host 0.0.0.0 --demo-only` and passes the
port in the `PORT` environment variable (the command reads it).
