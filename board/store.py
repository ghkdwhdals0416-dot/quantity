# 관리판의 기록을 비공개 GitHub 저장소에 저장하고, PR을 읽고 합친다. 화면은 app.py가 맡는다.
import base64
import copy
import json
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

KST = ZoneInfo("Asia/Seoul")
FILE = "board.json"
BASE = "team-share"  # 실제 사이트가 쓰는 브랜치. 여기로 가는 PR만 합친다
STAGES = ["제안", "시험", "동의", "적용"]


class BoardError(Exception):
    """화면에 그대로 보여줄 오류."""


def now():
    return datetime.now(KST).isoformat(timespec="seconds")


def empty_board():
    return {"members": [], "changes": {}, "log": []}


def add_log(board, kind, text, by, change=None):
    board["log"].append({
        "id": uuid.uuid4().hex[:12], "at": now(), "type": kind, "text": text, "by": by,
        "change": change["id"] if change else "", "title": change["title"] if change else "",
    })


class GitHub:
    def __init__(self, token, data_repo, app_repo, api="https://api.github.com"):
        self.data_repo, self.app_repo, self.api = data_repo, app_repo, api
        self.http = requests.Session()
        self.http.headers.update({
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "Cache-Control": "no-cache",
        })
        self.private = False

    def call(self, method, path, ok=(200, 201), **options):
        try:
            answer = self.http.request(method, f"{self.api}/repos/{path}", timeout=20, **options)
        except requests.RequestException:
            raise BoardError("GitHub에 연결하지 못했습니다. 잠시 뒤 다시 해 주세요.") from None
        if answer.status_code == 401:
            raise BoardError("GitHub 토큰이 틀렸거나 기간이 끝났습니다. 새 토큰을 Streamlit Secrets에 넣어 주세요.")
        if answer.status_code >= 500 or answer.status_code == 429:
            raise BoardError("GitHub이 잠시 응답하지 않습니다. 조금 뒤 다시 해 주세요.")
        if answer.status_code not in ok:
            raise BoardError(f"GitHub 요청이 거절되었습니다 ({answer.status_code}). 토큰 권한과 저장소 이름을 확인해 주세요.")
        return answer

    # ----- 기록 -----
    def load(self):
        """(기록, 파일 버전)을 돌려준다. 파일이 아직 없으면 빈 기록."""
        if not self.private:
            if not self.call("GET", self.data_repo).json().get("private"):
                raise BoardError("기록 저장소가 공개로 되어 있습니다. 비공개(Private)로 바꾼 뒤 다시 열어 주세요.")
            self.private = True
        answer = self.call("GET", f"{self.data_repo}/contents/{FILE}", ok=(200, 404))
        if answer.status_code == 404:
            return empty_board(), None
        body = answer.json()
        if body.get("encoding") != "base64":
            raise BoardError("기록 파일이 너무 커졌습니다 (1MB 초과). 지운 기록을 완전히 삭제해 주세요.")
        try:
            return {**empty_board(), **json.loads(base64.b64decode(body["content"]))}, body["sha"]
        except ValueError:
            raise BoardError(f"기록 파일({FILE})의 형식이 깨졌습니다. 저장소의 이전 버전으로 되돌려 주세요.") from None

    def save(self, edit, message):
        """최신 기록을 다시 읽어 edit으로 고친 뒤 저장한다. 그 사이 남이 저장했으면 처음부터 다시 한다."""
        for attempt in range(6):
            board, version = self.load()
            board = copy.deepcopy(board)
            edit(board)
            text = json.dumps(board, ensure_ascii=False, indent=1)
            body = {"message": message, "content": base64.b64encode(text.encode()).decode()}
            if version:
                body["sha"] = version
            answer = self.call("PUT", f"{self.data_repo}/contents/{FILE}", ok=(200, 201, 409, 422), json=body)
            if answer.status_code < 300:
                return board
            time.sleep(0.3 * (attempt + 1))
        raise BoardError("여러 명이 동시에 저장하고 있습니다. 잠시 뒤 다시 해 주세요.")

    # ----- PR -----
    @staticmethod
    def _pr(data):
        return {
            "number": data["number"], "title": data["title"], "url": data["html_url"],
            "head": data["head"]["sha"], "branch": data["head"]["ref"], "base": data["base"]["ref"],
            "open": data["state"] == "open", "merged": bool(data.get("merged_at")),
            "merged_at": data.get("merged_at") or "", "conflict": data.get("mergeable") is False,
        }

    def pr(self, number):
        return self._pr(self.call("GET", f"{self.app_repo}/pulls/{int(number)}").json())

    def open_prs(self):
        answer = self.call("GET", f"{self.app_repo}/pulls", params={"state": "open", "base": BASE, "per_page": 100})
        return [self._pr(data) for data in answer.json()]

    def merge(self, pr):
        """시험하고 동의한 바로 그 버전(head)일 때만 합친다."""
        answer = self.call(
            "PUT", f"{self.app_repo}/pulls/{pr['number']}/merge", ok=(200, 403, 404, 405, 409, 422),
            json={"sha": pr["head"], "merge_method": "merge"})
        if answer.status_code == 200:
            return
        reason = {
            409: "그 사이 코드가 바뀌었습니다. 새로고침하고 다시 시험해 주세요.",
            405: "GitHub이 합치기를 막았습니다. 충돌이나 저장소의 보호 설정을 확인해 주세요.",
        }
        raise BoardError(reason.get(answer.status_code, "합칠 권한이 없습니다. 토큰의 Contents 권한을 Read and write로 바꿔 주세요."))


# ----- 규칙 -----
def version_key(change, pr):
    """시험과 동의가 어느 수정본에 대한 것인지 나타내는 값. 코드가 바뀌면 달라져 다시 받게 된다."""
    return f"{change['rev']}:{pr['head'] if pr else ''}"


def status(change, members, pr):
    """한 수정사항의 현재 상태. pr은 PR이 없으면 None."""
    key = version_key(change, pr)
    applied = change.get("status") == "applied" or bool(pr and pr["merged"])
    left = [c for c in change["checks"] if c.get("key") != key]
    votes = {n: v for n, v in change["votes"].items() if n in members and v["key"] == key}
    yes = [n for n, v in votes.items() if v["v"] == "yes"]
    no = [n for n, v in votes.items() if v["v"] == "no"]
    need = []
    if not pr:
        need.append("GitHub PR 연결")
    else:
        if pr["base"] != BASE:
            need.append(f"PR이 {BASE}로 향하게 바꾸기")
        if not pr["open"]:
            need.append("닫힌 PR 다시 열기")
        if pr["conflict"]:
            need.append("PR 충돌 해결")
    if left:
        need.append(f"확인값 {len(left)}개 확인")
    if not yes:
        need.append("1명 이상 동의")
    if applied:
        step, label = 4, "적용됨"
    elif not need:
        step, label = 3, "적용할 수 있음"
    elif not pr and not change["test"]:
        step, label = 0, "제안"
    else:
        step, label = (1, "시험 중") if left else (2, "동의 받는 중")
        if no:
            label = "수정 요청 있음"
    return {"key": key, "applied": applied, "left": len(left), "votes": votes, "yes": yes, "no": no,
            "need": need, "ready": not need and not applied, "step": step, "label": label}


def apply_change(github, change_id, by):
    """조건을 최신 자료로 다시 확인하고 합친 뒤 기록한다."""
    board, _ = github.load()
    change = board["changes"].get(change_id)
    if not change:
        raise BoardError("이미 삭제된 수정사항입니다.")
    pr = github.pr(change["pr"]) if change["pr"] else None
    state = status(change, board["members"], pr)
    if not state["ready"]:
        raise BoardError("아직 적용할 수 없습니다. 남은 일: " + (", ".join(state["need"]) or "없음 (이미 적용됨)"))
    github.merge(pr)
    try:
        github.save(lambda b: mark_applied(b, change_id, by), "적용 기록")
    except BoardError as error:
        raise BoardError(f"합치기는 끝났지만 기록하지 못했습니다. {error}") from None


def mark_applied(board, change_id, by, text="실제 사이트에 적용했습니다"):
    change = board["changes"].get(change_id)
    if change and change.get("status") != "applied":
        change.update(status="applied", applied_at=now(), applied_by=by)
        add_log(board, "apply", text, by, change)
