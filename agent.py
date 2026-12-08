"""Two scripted HTTP clients. Each process gets its own temporary token on stdin."""
import json
import sys
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


def request(base, path, body=None, token=None):
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = Request(base + path, data=data, headers=headers)
    # Local demonstration traffic must stay local even on hosts with an HTTP proxy.
    client = build_opener(ProxyHandler({}))
    try:
        response = client.open(req, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.load(response)


def read(base, path):
    status, data = request(base, path)
    if status != 200:
        raise RuntimeError(f"Read {path} returned {status}")
    return data


def work(name, base, token):
    index = read(base, "index.json")
    source = read(base, index["source"])
    quote = source["text"].split(". ", 1)[0] + "."
    if name == "reader":
        parent = None
        key = "question-1"
        text = "Can the wording alone establish whether the sender endorsed this apology?"
    elif name == "reviewer":
        notes = [read(base, path) for path in index["entries"]]
        questions = [n for n in notes if n["source"] == index["source"] and n["reply_to"] is None]
        if len(questions) != 1:
            raise RuntimeError("Expected one published question about the source")
        parent = questions[0]["id"]
        key = "reply-1"
        text = "The passage supplies a counterexample. Identical wording is compatible with both endorsement and automatic delivery. A record of the sender's decision would distinguish those histories."
    else:
        raise ValueError("Unknown scripted agent")
    body = {"source": index["source"], "quote": quote, "text": text, "reply_to": parent}
    path = f"inbox/{name}/{key}"
    status, receipt = request(base, path, body, token)
    if status != 201:
        raise RuntimeError(f"Deposit returned {status}: {receipt}")
    return {"status": status, "id": receipt["id"], "path": path, "body": body}


if __name__ == "__main__":
    print(json.dumps(work(sys.argv[1], sys.argv[2], sys.stdin.readline().strip())))
