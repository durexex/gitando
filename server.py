#!/usr/bin/env python3
"""Flask API + static server for the PR dashboard."""

from __future__ import annotations

import os
from datetime import datetime, timezone

from flask import Flask, jsonify, request, send_from_directory

import git


def parse_date(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def error(message: str, status: int = 400):
    return jsonify({"error": message}), status


def get_common_params():
    start_raw = request.args.get("start")
    end_raw = request.args.get("end")
    repo = request.args.get("repo")
    org = request.args.get("org") or os.getenv("GITHUB_ORG")
    user = request.args.get("user")
    commit_mode = request.args.get("commit_mode") or "committer"
    commit_branches = request.args.get("commit_branches")

    if not start_raw or not end_raw:
        return None, error("Parametros start e end sao obrigatorios.")
    if repo:
        org = None
        if "/" not in repo:
            return None, error("Repositorio invalido. Use o formato owner/nome.")
    if not repo and not org:
        return None, error("Informe repo ou org.")

    try:
        start = parse_date(start_raw)
        end = parse_date(end_raw).replace(
            hour=23, minute=59, second=59, microsecond=999999
        )
    except ValueError:
        return None, error("Datas invalidas. Use YYYY-MM-DD.")

    if start > end:
        return None, error("start deve ser menor ou igual a end.")

    return {
        "start": start,
        "end": end,
        "repo": repo,
        "org": org,
        "user": user,
        "commit_mode": commit_mode,
        "commit_branches": commit_branches,
    }, None


def build_app() -> Flask:
    git.load_dotenv()
    web_dir = os.path.join(os.path.dirname(__file__), "web")
    app = Flask(__name__, static_folder=web_dir, static_url_path="")

    @app.route("/")
    def index():
        return send_from_directory(web_dir, "index.html")

    def counts_response(kind: str):
        params, err = get_common_params()
        if err:
            return err
        try:
            user = (params.get("user") or "").strip()
            if user:
                counts = git.get_counts_by_repo_for_user(
                    repo=params["repo"],
                    org=params["org"],
                    start=params["start"],
                    end=params["end"],
                    kind=kind,
                    commit_mode=params["commit_mode"],
                    commit_branches=params["commit_branches"],
                    token=None,
                    base_url=os.getenv("GITHUB_API_URL", "https://api.github.com"),
                    user=user,
                )
            else:
                counts = git.get_counts(
                    repo=params["repo"],
                    org=params["org"],
                    start=params["start"],
                    end=params["end"],
                    kind=kind,
                    commit_mode=params["commit_mode"],
                    commit_branches=params["commit_branches"],
                    token=None,
                    base_url=os.getenv("GITHUB_API_URL", "https://api.github.com"),
                )
        except Exception as exc:
            return error(str(exc), 500)
        return jsonify({"counts": dict(counts)})

    @app.route("/api/prs")
    def prs():
        return counts_response("prs")

    @app.route("/api/commits")
    def commits():
        return counts_response("commits")

    @app.route("/api/reviews")
    def reviews():
        return counts_response("reviews")

    @app.route("/api/comments")
    def comments():
        return counts_response("comments")

    return app


app = build_app()


if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    app.run(host=host, port=port, debug=False)
