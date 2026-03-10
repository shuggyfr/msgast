

import os
import sys
import sqlite3
import json
import subprocess
import tempfile
from datetime import datetime, timedelta
from typing import Optional
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import whisper

# ============================================================
# CONFIG
# ============================================================

API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
CHAT_DB_PATH = os.path.expanduser("~/Library/Messages/chat.db")
MODEL = "claude-sonnet-4-20250514"

# ============================================================
# WHISPER MODEL (loads once on first use)
# ============================================================

whisper_model = None

def get_whisper_model():
    global whisper_model
    if whisper_model is None:
        
        whisper_model = whisper.load_model("base")
    return whisper_model

# ============================================================
# APP SETUP
# ============================================================

app = FastAPI(title="MsgAst", description="iMessage Intelligence Tool")
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

# ============================================================
# DATABASE LAYER
# ============================================================

def get_db():
    """Get a connection to the Messages database."""
    try:
        conn = sqlite3.connect(CHAT_DB_PATH)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.OperationalError:
        raise HTTPException(
            status_code=500,
            detail="Cannot access Messages database. Grant Full Disk Access to Terminal in System Settings."
        )


def fetch_chats():
    """Get a list of all conversations with message counts."""
    conn = get_db()
    query = """
    SELECT
        c.rowid as chat_id,
        c.chat_identifier,
        c.display_name,
        COUNT(cmj.message_id) as message_count,
        MAX(m.date) as last_message_date
    FROM chat c
    LEFT JOIN chat_message_join cmj ON c.rowid = cmj.chat_id
    LEFT JOIN message m ON cmj.message_id = m.rowid
    WHERE m.text IS NOT NULL AND m.text != ''
    GROUP BY c.rowid
    HAVING message_count > 0
    ORDER BY last_message_date DESC
    """
    rows = conn.execute(query).fetchall()
    conn.close()

    apple_epoch = datetime(2001, 1, 1)
    chats = []
    for row in rows:
        last_date = None
        if row["last_message_date"]:
            last_date = (apple_epoch + timedelta(seconds=row["last_message_date"] / 1_000_000_000)).strftime("%Y-%m-%d %H:%M")

        chats.append({
            "chat_id": row["chat_id"],
            "name": row["display_name"] or row["chat_identifier"] or "Unknown",
            "identifier": row["chat_identifier"],
            "message_count": row["message_count"],
            "last_message": last_date
        })
    return chats


def fetch_messages(chat_id: int = None, hours: int = 24, contact: str = None, limit: int = 300):
    """Fetch messages, optionally filtered by chat, time, or contact."""
    conn = get_db()

    apple_epoch = datetime(2001, 1, 1)
    cutoff = datetime.now() - timedelta(hours=hours)
    apple_timestamp = int((cutoff - apple_epoch).total_seconds() * 1_000_000_000)

    conditions = ["m.date > ?", "m.text IS NOT NULL", "m.text != ''"]
    params = [apple_timestamp]

    if chat_id:
        conditions.append("c.rowid = ?")
        params.append(chat_id)

    if contact:
        conditions.append("(c.display_name LIKE ? OR c.chat_identifier LIKE ? OR h.id LIKE ?)")
        contact_pattern = f"%{contact}%"
        params.extend([contact_pattern, contact_pattern, contact_pattern])

    where = " AND ".join(conditions)

    query = f"""
    SELECT
        m.text,
        m.is_from_me,
        m.date as timestamp,
        c.display_name,
        c.chat_identifier,
        c.rowid as chat_id,
        h.id as sender_id
    FROM message m
    LEFT JOIN chat_message_join cmj ON m.rowid = cmj.message_id
    LEFT JOIN chat c ON cmj.chat_id = c.rowid
    LEFT JOIN handle h ON m.handle_id = h.rowid
    WHERE {where}
    ORDER BY m.date DESC
    LIMIT ?
    """
    params.append(limit)

    rows = conn.execute(query, params).fetchall()
    conn.close()

    messages = []
    for row in rows:
        msg_time = apple_epoch + timedelta(seconds=row["timestamp"] / 1_000_000_000)
        chat_name = row["display_name"] or row["chat_identifier"] or "Unknown"
        sender = "Me" if row["is_from_me"] else (row["sender_id"] or chat_name)

        messages.append({
            "time": msg_time.strftime("%Y-%m-%d %H:%M"),
            "sender": sender,
            "text": row["text"],
            "chat_name": chat_name,
            "chat_id": row["chat_id"]
        })

    messages.reverse()

    # Fetch and transcribe voice notes
    voice_notes = fetch_voice_notes(chat_id=chat_id, hours=hours, contact=contact)
    print(f"  Found {len(voice_notes)} voice note(s)")
    for note in voice_notes:
        print(f"  Transcribing: {note['filepath']}")
        transcript = transcribe_voice_note(note["filepath"])
        print(f"  Result: {transcript[:80]}...")
        messages.append({
            "time": note["time"],
            "sender": note["sender"],
            "text": f"[Voice Note] {transcript}",
            "chat_name": note["chat_name"],
            "chat_id": chat_id
        })

    # Re-sort by time since voice notes were added at the end
    messages.sort(key=lambda m: m["time"])

    return messages


def fetch_voice_notes(chat_id=None, hours=24, contact=None):
    """Fetch voice note attachments and their file paths."""
    conn = get_db()

    apple_epoch = datetime(2001, 1, 1)
    cutoff = datetime.now() - timedelta(hours=hours)
    apple_timestamp = int((cutoff - apple_epoch).total_seconds() * 1_000_000_000)

    conditions = [
        "m.date > ?",
        "(a.mime_type LIKE 'audio/%' OR a.mime_type LIKE '%coreaudio%' OR a.filename LIKE '%.caf' OR a.filename LIKE '%.m4a')"
    ]
    params = [apple_timestamp]

    if chat_id:
        conditions.append("c.rowid = ?")
        params.append(chat_id)

    if contact:
        conditions.append("(c.display_name LIKE ? OR c.chat_identifier LIKE ? OR h.id LIKE ?)")
        contact_pattern = f"%{contact}%"
        params.extend([contact_pattern, contact_pattern, contact_pattern])

    where = " AND ".join(conditions)

    query = f"""
    SELECT
        a.filename,
        a.mime_type,
        m.date as timestamp,
        m.is_from_me,
        c.display_name,
        c.chat_identifier,
        c.rowid as chat_id,
        h.id as sender_id
    FROM attachment a
    JOIN message_attachment_join maj ON a.rowid = maj.attachment_id
    JOIN message m ON maj.message_id = m.rowid
    LEFT JOIN chat_message_join cmj ON m.rowid = cmj.message_id
    LEFT JOIN chat c ON cmj.chat_id = c.rowid
    LEFT JOIN handle h ON m.handle_id = h.rowid
    WHERE {where}
    ORDER BY m.date ASC
    """

    rows = conn.execute(query, params).fetchall()
    conn.close()

    notes = []
    print(f"  Voice note query returned {len(rows)} row(s)")
    for row in rows:
        filepath = row["filename"]
        if filepath and filepath.startswith("~"):
            filepath = os.path.expanduser(filepath)

        if filepath and os.path.exists(filepath):
            msg_time = apple_epoch + timedelta(seconds=row["timestamp"] / 1_000_000_000)
            sender = "Me" if row["is_from_me"] else (row["sender_id"] or row["display_name"] or "Unknown")
            chat_name = row["display_name"] or row["chat_identifier"] or "Unknown"

            notes.append({
                "filepath": filepath,
                "time": msg_time.strftime("%Y-%m-%d %H:%M"),
                "sender": sender,
                "chat_name": chat_name
            })
        else:
            print(f"  Voice note file not found: {filepath}")

    return notes


def transcribe_voice_note(filepath):
    """Convert .caf to .wav, then transcribe with Whisper."""
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav_path = tmp.name

    try:
        # Convert to wav using ffmpeg
        subprocess.run(
            ["ffmpeg", "-y", "-i", filepath, "-ar", "16000", "-ac", "1", wav_path],
            capture_output=True, check=True
        )

        # Transcribe
        model = get_whisper_model()
        result = model.transcribe(wav_path)
        return result["text"].strip()

    except subprocess.CalledProcessError:
        return "[Could not convert audio file]"
    except Exception as e:
        return f"[Transcription failed: {e}]"
    finally:
        if os.path.exists(wav_path):
            os.remove(wav_path)


# ============================================================
# AI LAYER
# ============================================================

def ask_claude(prompt: str, messages: list):
    """Send messages and a user prompt to Claude for analysis."""
    try:
        from anthropic import Anthropic
    except ImportError:
        raise HTTPException(status_code=500, detail="anthropic package not installed. Run: pip install anthropic")

    if not API_KEY:
        raise HTTPException(status_code=500, detail="No API key. Set ANTHROPIC_API_KEY environment variable.")

    client = Anthropic(api_key=API_KEY)

    # Format messages into readable text
    formatted = []
    current_chat = None
    for msg in messages:
        if msg["chat_name"] != current_chat:
            current_chat = msg["chat_name"]
            formatted.append(f"\n=== Chat: {current_chat} ===")
        formatted.append(f"[{msg['time']}] {msg['sender']}: {msg['text']}")

    conversation_text = "\n".join(formatted)
    msg_count = len(messages)

    system_prompt = """You are MsgAst, an iMessage analysis assistant. You have access to the user's iMessage conversations and your job is to answer their questions about those conversations.

Be concise and direct. Use bullet points for lists. If the messages don't contain what the user is asking about, say so clearly. Never make up information that isn't in the messages.

When extracting information like dates, links, addresses, or action items, quote the relevant message so the user knows the source.

Messages prefixed with [Voice Note] are transcriptions of audio messages. Treat them the same as regular text messages."""

    user_message = f"""Here are {msg_count} iMessages from the user's conversations:

--- MESSAGES ---
{conversation_text}
--- END MESSAGES ---

User's request: {prompt}"""

    response = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        system=system_prompt,
        messages=[{"role": "user", "content": user_message}]
    )

    return response.content[0].text


# ============================================================
# API ROUTES
# ============================================================

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    """Serve the frontend."""
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/api/chats")
async def list_chats():
    """List all conversations."""
    try:
        chats = fetch_chats()
        return {"chats": chats}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/ask")
async def ask(request: Request):
    """
    Main endpoint. Send a prompt and optional filters,
    get an AI-powered answer about your messages.
    """
    body = await request.json()
    prompt = body.get("prompt", "").strip()
    chat_id = body.get("chat_id")
    hours = body.get("hours", 24)
    contact = body.get("contact")

    if not prompt:
        raise HTTPException(status_code=400, detail="No prompt provided.")

    # Fetch relevant messages
    messages = fetch_messages(chat_id=chat_id, hours=hours, contact=contact)

    if not messages:
        return {
            "response": "No messages found for the selected filters. Try increasing the time range or changing the chat.",
            "message_count": 0
        }

    # Ask Claude
    answer = ask_claude(prompt, messages)

    return {
        "response": answer,
        "message_count": len(messages),
        "time_range": f"Last {hours} hours"
    }


@app.get("/api/messages")
async def get_messages(chat_id: int = None, hours: int = 24, contact: str = None):
    """Get raw messages (for preview/debugging)."""
    messages = fetch_messages(chat_id=chat_id, hours=hours, contact=contact)
    return {"messages": messages, "count": len(messages)}


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":
    import uvicorn

    print()
    print("  MsgAst - iMessage Intelligence Tool")
    print("  =====================================  ")
    print("  Open http://localhost:8000 in your browser")
    print()

    if not API_KEY:
        print("  WARNING: No ANTHROPIC_API_KEY set.")
        print("  Run: export ANTHROPIC_API_KEY='sk-ant-...'")
        print()

    uvicorn.run(app, host="127.0.0.1", port=8000)