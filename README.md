# MsgAst

A local iMessage intelligence tool. Ask anything about your conversations through a clean web interface.

## What it does

- Reads your macOS Messages database locally (nothing leaves your machine except the API call)
- Lets you ask open-ended questions about your conversations
- Filter by specific chat, time range, or search across everything
- Powered by Claude for analysis

## Examples

- "Summarize my recent chats"
- "Any meetings or plans mentioned?"
- "What did Sarah say about the deadline?"
- "Extract all links shared this week"
- "What action items were discussed in the team chat?"
- "Any addresses or locations mentioned?"

## Setup

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Set your API key
export ANTHROPIC_API_KEY="sk-ant-your-key-here"

# 3. Grant Full Disk Access to Terminal
#    System Settings > Privacy & Security > Full Disk Access > enable Terminal

# 4. Run
python app.py

# 5. Open browser
#    http://localhost:8000
```

## Requirements

- macOS with Messages app logged into your Apple ID
- Python 3.9+
- Anthropic API key (get one at console.anthropic.com)

## Privacy

Your messages are read locally from the SQLite database on your Mac. The only external call is to the Anthropic API to process your prompt. No data is stored or sent anywhere else.
