#!/usr/bin/env python3
"""
PixelSwarm — WebSocket backend
Manages rooms, connected pixel-phones, and real-time frame broadcasting.
"""
import asyncio
import json
import uuid
import time
from typing import Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# In-memory state
# ---------------------------------------------------------------------------

rooms: dict[str, "Room"] = {}


class Room:
    def __init__(self, room_id: str, host_id: str):
        self.room_id = room_id
        self.host_id = host_id
        self.created_at = time.time()

        # Grid settings
        self.cols = 4
        self.rows = 4

        # Frames: list of lists of hex color strings, length = rows*cols each
        self.frames: list[list[str]] = [["#000000"] * (self.cols * self.rows)]
        self.current_frame = 0
        self.fps = 1  # frames per second for playback
        self.playing = False

        # Connected websockets: pixel_index → ws
        self.pixel_connections: dict[str, "PixelClient"] = {}
        # Host websocket
        self.host_ws: Optional[WebSocket] = None
        # Playback task
        self._playback_task: Optional[asyncio.Task] = None

    def total_pixels(self):
        return self.cols * self.rows

    def get_state_for_host(self):
        """Full state snapshot for the controller."""
        return {
            "type": "state",
            "room_id": self.room_id,
            "cols": self.cols,
            "rows": self.rows,
            "frames": self.frames,
            "current_frame": self.current_frame,
            "fps": self.fps,
            "playing": self.playing,
            "connected_pixels": [
                {
                    "client_id": cid,
                    "pixel_index": pc.pixel_index,
                    "name": pc.name,
                    "connected": True,
                }
                for cid, pc in self.pixel_connections.items()
            ],
        }

    async def broadcast_frame(self, frame_index: int):
        """Send each pixel its color for the given frame."""
        if frame_index >= len(self.frames):
            return
        frame = self.frames[frame_index]
        # Tell pixels their color
        tasks = []
        for cid, pc in list(self.pixel_connections.items()):
            if pc.pixel_index is not None and pc.pixel_index < len(frame):
                color = frame[pc.pixel_index]
                try:
                    tasks.append(pc.ws.send_text(json.dumps({
                        "type": "color",
                        "color": color,
                        "frame": frame_index,
                        "pixel_index": pc.pixel_index,
                    })))
                except Exception:
                    pass
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # Tell host current frame
        if self.host_ws:
            try:
                await self.host_ws.send_text(json.dumps({
                    "type": "frame_change",
                    "current_frame": frame_index,
                    "playing": self.playing,
                }))
            except Exception:
                pass

    async def start_playback(self):
        if self._playback_task and not self._playback_task.done():
            self._playback_task.cancel()
        self.playing = True
        self._playback_task = asyncio.create_task(self._playback_loop())

    async def stop_playback(self):
        self.playing = False
        if self._playback_task and not self._playback_task.done():
            self._playback_task.cancel()
        await self.broadcast_frame(self.current_frame)

    async def _playback_loop(self):
        while self.playing:
            await self.broadcast_frame(self.current_frame)
            interval = 1.0 / max(0.1, self.fps)
            await asyncio.sleep(interval)
            if len(self.frames) > 1:
                self.current_frame = (self.current_frame + 1) % len(self.frames)

    async def notify_host_connections(self):
        if self.host_ws:
            try:
                await self.host_ws.send_text(json.dumps({
                    "type": "connections_update",
                    "connected_pixels": [
                        {
                            "client_id": cid,
                            "pixel_index": pc.pixel_index,
                            "name": pc.name,
                            "connected": True,
                        }
                        for cid, pc in self.pixel_connections.items()
                    ],
                }))
            except Exception:
                pass


class PixelClient:
    def __init__(self, client_id: str, ws: WebSocket):
        self.client_id = client_id
        self.ws = ws
        self.pixel_index: Optional[int] = None
        self.name: str = f"Phone {client_id[:4]}"


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------

class CreateRoomReq(BaseModel):
    pass  # host creates room with no params; defaults to 4x4


@app.post("/api/rooms")
async def create_room():
    room_id = str(uuid.uuid4())[:8].upper()
    host_id = str(uuid.uuid4())
    rooms[room_id] = Room(room_id, host_id)
    return {"room_id": room_id, "host_id": host_id}


@app.get("/api/rooms/{room_id}")
async def get_room(room_id: str):
    room = rooms.get(room_id.upper())
    if not room:
        raise HTTPException(404, "Room not found")
    return {
        "room_id": room.room_id,
        "cols": room.cols,
        "rows": room.rows,
        "total_pixels": room.total_pixels(),
        "connected_count": len(room.pixel_connections),
    }


# ---------------------------------------------------------------------------
# WebSocket — Host (controller)
# ---------------------------------------------------------------------------

@app.websocket("/ws/host/{room_id}/{host_id}")
async def host_ws(websocket: WebSocket, room_id: str, host_id: str):
    room = rooms.get(room_id.upper())
    if not room or room.host_id != host_id:
        await websocket.close(code=4003)
        return

    await websocket.accept()
    room.host_ws = websocket

    # Send full state on connect
    await websocket.send_text(json.dumps(room.get_state_for_host()))

    # Broadcast current frame to pixels
    await room.broadcast_frame(room.current_frame)

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            await handle_host_message(room, msg)
    except (WebSocketDisconnect, Exception):
        room.host_ws = None
        await room.stop_playback()


async def handle_host_message(room: Room, msg: dict):
    action = msg.get("action")

    if action == "set_grid":
        cols = max(1, min(10, int(msg.get("cols", room.cols))))
        rows = max(1, min(10, int(msg.get("rows", room.rows))))
        old_total = room.total_pixels()
        new_total = cols * rows
        room.cols = cols
        room.rows = rows
        # Resize all frames
        for i, frame in enumerate(room.frames):
            if len(frame) < new_total:
                room.frames[i] = frame + ["#000000"] * (new_total - len(frame))
            else:
                room.frames[i] = frame[:new_total]
        await room.broadcast_frame(room.current_frame)
        if room.host_ws:
            await room.host_ws.send_text(json.dumps(room.get_state_for_host()))

    elif action == "set_pixel_color":
        frame_idx = msg.get("frame", room.current_frame)
        pixel_idx = msg.get("pixel_index")
        color = msg.get("color", "#000000")
        if 0 <= frame_idx < len(room.frames) and 0 <= pixel_idx < len(room.frames[frame_idx]):
            room.frames[frame_idx][pixel_idx] = color
        # If editing current frame and not playing, push update to pixels
        if frame_idx == room.current_frame and not room.playing:
            await room.broadcast_frame(room.current_frame)

    elif action == "set_frame_colors":
        frame_idx = msg.get("frame", room.current_frame)
        colors = msg.get("colors", [])
        if 0 <= frame_idx < len(room.frames):
            for i, c in enumerate(colors):
                if i < len(room.frames[frame_idx]):
                    room.frames[frame_idx][i] = c
        if frame_idx == room.current_frame and not room.playing:
            await room.broadcast_frame(room.current_frame)

    elif action == "add_frame":
        # Duplicate current frame or add blank
        duplicate = msg.get("duplicate", False)
        if duplicate and room.frames:
            new_frame = list(room.frames[room.current_frame])
        else:
            new_frame = ["#000000"] * room.total_pixels()
        insert_idx = msg.get("after", len(room.frames) - 1) + 1
        room.frames.insert(insert_idx, new_frame)
        room.current_frame = insert_idx
        await room.broadcast_frame(room.current_frame)
        if room.host_ws:
            await room.host_ws.send_text(json.dumps(room.get_state_for_host()))

    elif action == "delete_frame":
        frame_idx = msg.get("frame", room.current_frame)
        if len(room.frames) > 1:
            room.frames.pop(frame_idx)
            room.current_frame = min(room.current_frame, len(room.frames) - 1)
        await room.broadcast_frame(room.current_frame)
        if room.host_ws:
            await room.host_ws.send_text(json.dumps(room.get_state_for_host()))

    elif action == "goto_frame":
        frame_idx = msg.get("frame", 0)
        if 0 <= frame_idx < len(room.frames):
            room.current_frame = frame_idx
        if not room.playing:
            await room.broadcast_frame(room.current_frame)
            if room.host_ws:
                await room.host_ws.send_text(json.dumps({
                    "type": "frame_change",
                    "current_frame": room.current_frame,
                    "playing": room.playing,
                }))

    elif action == "play":
        await room.start_playback()

    elif action == "stop":
        await room.stop_playback()

    elif action == "set_fps":
        room.fps = max(0.1, min(30, float(msg.get("fps", 1))))

    elif action == "assign_pixel":
        client_id = msg.get("client_id")
        pixel_index = msg.get("pixel_index")
        if client_id in room.pixel_connections:
            room.pixel_connections[client_id].pixel_index = pixel_index
            # Push the color immediately
            if not room.playing:
                pc = room.pixel_connections[client_id]
                if pc.pixel_index is not None and pc.pixel_index < len(room.frames[room.current_frame]):
                    color = room.frames[room.current_frame][pc.pixel_index]
                    try:
                        await pc.ws.send_text(json.dumps({
                            "type": "color",
                            "color": color,
                            "frame": room.current_frame,
                            "pixel_index": pc.pixel_index,
                        }))
                    except Exception:
                        pass
        await room.notify_host_connections()

    elif action == "flash_all":
        color = msg.get("color", "#ffffff")
        tasks = []
        for cid, pc in list(room.pixel_connections.items()):
            try:
                tasks.append(pc.ws.send_text(json.dumps({
                    "type": "flash",
                    "color": color,
                })))
            except Exception:
                pass
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    elif action == "rename_pixel":
        client_id = msg.get("client_id")
        name = msg.get("name", "")
        if client_id in room.pixel_connections and name:
            room.pixel_connections[client_id].name = name[:30]
        await room.notify_host_connections()


# ---------------------------------------------------------------------------
# WebSocket — Pixel client (phone showing color)
# ---------------------------------------------------------------------------

@app.websocket("/ws/pixel/{room_id}")
async def pixel_ws(websocket: WebSocket, room_id: str):
    room = rooms.get(room_id.upper())
    if not room:
        await websocket.close(code=4004)
        return

    await websocket.accept()
    client_id = str(uuid.uuid4())[:8]
    pc = PixelClient(client_id, websocket)
    room.pixel_connections[client_id] = pc

    # Auto-assign to first unoccupied pixel index
    assigned = {c.pixel_index for c in room.pixel_connections.values() if c.pixel_index is not None}
    for i in range(room.total_pixels()):
        if i not in assigned:
            pc.pixel_index = i
            break

    # Welcome message
    await websocket.send_text(json.dumps({
        "type": "welcome",
        "client_id": client_id,
        "room_id": room_id.upper(),
        "pixel_index": pc.pixel_index,
        "name": pc.name,
    }))

    # Push current color
    if pc.pixel_index is not None and pc.pixel_index < len(room.frames[room.current_frame]):
        color = room.frames[room.current_frame][pc.pixel_index]
        await websocket.send_text(json.dumps({
            "type": "color",
            "color": color,
            "frame": room.current_frame,
            "pixel_index": pc.pixel_index,
        }))

    # Notify host
    await room.notify_host_connections()

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            # Pixel can send: { "action": "set_name", "name": "..." }
            if msg.get("action") == "set_name":
                name = msg.get("name", "")[:30]
                if name:
                    pc.name = name
                    await room.notify_host_connections()
    except (WebSocketDisconnect, Exception):
        room.pixel_connections.pop(client_id, None)
        await room.notify_host_connections()


# ---------------------------------------------------------------------------

@app.get('/api/health')
async def health():
    return {'status': 'ok', 'rooms': len(rooms)}


# Serve static frontend
# ---------------------------------------------------------------------------
app.mount("/", StaticFiles(directory="static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    import os
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
