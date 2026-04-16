# PixelSwarm 🟣

> Turn phones into a living pixel display. One phone controls the show — the rest each show one color, forming a giant pixel grid.

## Deploy in 5 minutes (Railway — free)

Railway natively supports Python + WebSockets with no spin-down. No credit card needed to start.

### Step 1 — Put the code on GitHub

1. Create a new GitHub repo (can be private)
2. Upload all these files:
   ```
   server.py
   requirements.txt
   Procfile
   railway.toml
   static/
     index.html
   ```
   Easiest way: drag-and-drop into the GitHub web UI, or use the GitHub Desktop app.

### Step 2 — Deploy on Railway

1. Go to [railway.app](https://railway.app) and sign in with GitHub
2. Click **New Project → Deploy from GitHub repo**
3. Select your repo
4. Railway auto-detects Python and starts deploying (takes ~90 seconds)
5. Click **Settings → Networking → Generate Domain**
6. Your app is live at `https://your-app-name.up.railway.app` ✅

That's it — no environment variables, no config changes needed.

### Step 3 — Use it

- Open the URL on your phone or laptop → tap **Start as Controller**
- Share the invite link with friends → each phone joins as a pixel
- Paint the grid, animate frames, flash all phones

---

## Run locally (no internet needed)

```bash
# Install Python 3.10+, then:
pip install fastapi "uvicorn[standard]"

# Start the server
python server.py

# Open http://localhost:8000 in your browser
```

---

## Deploy on Render (alternative)

Render also works but has a 15-minute spin-down on the free tier (first request after idle takes ~30s to wake up). Fine for demos.

1. Go to [render.com](https://render.com) → **New Web Service**
2. Connect your GitHub repo
3. Set **Runtime** = Python, **Build Command** = `pip install -r requirements.txt`
4. Set **Start Command** = `uvicorn server:app --host 0.0.0.0 --port $PORT`
5. Deploy → grab your `.onrender.com` URL
6. To prevent spin-down: sign up at [UptimeRobot](https://uptimerobot.com) (free) and add an HTTP monitor pointing to `https://your-app.onrender.com/api/health` with a 14-minute interval.

---

## How it works

```
Browser (Controller) ──WebSocket──► FastAPI server ──WebSocket──► Phone 1
                                         │              └────────► Phone 2
                                         │              └────────► Phone N
                                    (in-memory rooms,
                                     frame state,
                                     asyncio playback loop)
```

- **No database needed** — all state is in-memory (rooms reset on server restart)
- **One HTML file** — the entire frontend is `static/index.html`
- **Zero build step** — pure HTML/CSS/JS, no bundler

---

## File structure

```
pixelswarm/
├── server.py          ← FastAPI backend + WebSocket logic
├── requirements.txt   ← fastapi, uvicorn
├── Procfile           ← Railway/Render start command
├── railway.toml       ← Railway config
├── README.md          ← This file
└── static/
    └── index.html     ← Entire frontend (controller + pixel views)
```

---

## Room codes

Room codes are 8-character alphanumeric IDs (e.g. `3C2347B5`). Rooms live in memory — they reset if the server restarts. For permanent rooms, a SQLite layer would be the next step.
