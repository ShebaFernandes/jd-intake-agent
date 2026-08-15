import sqlite3
import uuid
import json

from flask import Flask, jsonify, render_template, request
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from jd_intake_pipeline import build_graph, llm, extract_text, _strip_code_fence
from jobs_db import get_recent_jobs

app = Flask(__name__)

# check_same_thread=False: Flask's dev server can serve requests on a different
# thread than the one that opened this connection.
_conn = sqlite3.connect("checkpoints.sqlite", check_same_thread=False)
checkpointer = SqliteSaver(_conn)
graph = build_graph(checkpointer)


def _format_result(result: dict) -> str:
    """Same summary the CLI prints, joined into one chat message."""
    lines = [f"Status: {result['status']}"] + [f"- {line}" for line in result["log"]]
    if result["status"] == "published":
        lines.append(f"Published job_id: {result['job_id']}")
    return "\n".join(lines)


def classify_intent(message: str) -> dict:
    prompt = (
        "Classify this chat message as 'submit' (pasting/describing a NEW job to "
        "post) or 'query' (asking to see EXISTING job postings). If query, extract "
        "how many jobs they want (default 3) and whether they want just titles or "
        'full details. Reply as strict JSON only, no markdown fences: '
        '{"intent": "submit"|"query", "limit": <int>, "fields": "titles"|"full"}.\n\n'
        f"Message:\n{message}"
    )
    response = llm.invoke(prompt)
    text = _strip_code_fence(extract_text(response.content))
    return json.loads(text)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/chat", methods=["POST"])
def chat():
    data = request.json
    message = data.get("message", "")
    thread_id = data.get("thread_id")

    if thread_id:
        # An open thread means the pipeline is mid-pause waiting on a missing
        # field - this message is the answer, not a new submission.
        config = {"configurable": {"thread_id": thread_id}}
        result = graph.invoke(Command(resume=message), config=config)

    else:
        intent = classify_intent(message)

        if intent["intent"] == "query":
            jobs = get_recent_jobs(intent.get("limit", 3))
            if intent.get("fields") == "titles":
                reply = "\n".join(f"- {j['title']}" for j in jobs) or "No jobs found."
            else:
                reply = "\n\n".join(
                    f"{j['title']} @ {j['company']} ({j['location']}, {j['exp']}, {j['work_mode']})"
                    for j in jobs
                ) or "No jobs found."
            return jsonify({"reply": reply, "thread_id": None, "done": True})

        thread_id = str(uuid.uuid4())
        config = {"configurable": {"thread_id": thread_id}}
        result = graph.invoke({"raw_jd": message}, config=config)

        

    if "__interrupt__" in result:
        question = result["__interrupt__"][0].value["question"]
        return jsonify({"reply": question, "thread_id": thread_id, "done": False})

    return jsonify({"reply": _format_result(result), "thread_id": None, "done": True})


if __name__ == "__main__":
    app.run(debug=True)
