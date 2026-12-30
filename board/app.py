# 물량산출 앱 수정 관리판 화면. 저장과 규칙은 store.py가 맡는다.
import hmac
import re
import time
import uuid
from datetime import date, datetime
from datetime import time as clock
from io import BytesIO
from pathlib import Path

import pandas as pd
import streamlit as st

import store
from store import BoardError

LIVE = "https://quantity-5tdfhqtuvqmgujecekpqgk.streamlit.app/"
SETTINGS = ("password", "github_token", "data_repo", "app_repo")
MAIN = {"git", "edit", "apply", "yes", "no", "note"}  # 보고서에 쓸 만한 기록 종류

st.set_page_config(page_title="물량산출 앱 수정 관리", layout="wide")


def esc(text):
    """팀원이 쓴 글자가 서식으로 바뀌지 않고 그대로 보이게 한다."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|~$<>:&])", r"\\\1", str(text)).replace("\n", "  \n")


def when(text, form="%m. %d. %H:%M"):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(store.KST).strftime(form)
    except ValueError:
        return ""


# ----- 들어오기 -----
def login():
    if missing := [name for name in SETTINGS if not st.secrets.get(name)]:
        st.error("Streamlit Secrets에 빠진 값이 있습니다: " + ", ".join(missing))
        st.stop()
    if len(st.secrets["password"]) < 10:
        st.error("팀 비밀번호가 너무 짧습니다. Secrets에서 10자 이상으로 바꿔 주세요.")
        st.stop()
    if st.session_state.get("in"):
        return
    st.title("물량산출 앱 수정 관리")
    with st.form("login", width=420):
        word = st.text_input("팀 비밀번호", type="password")
        if st.form_submit_button("들어가기", type="primary"):
            time.sleep(1)  # 비밀번호를 마구 넣어 보는 것을 늦춘다
            if hmac.compare_digest(word.encode(), st.secrets["password"].encode()):
                st.session_state["in"] = True
                st.rerun()
            st.error("비밀번호가 맞지 않습니다.")
    st.stop()


@st.cache_resource
def github(token, data_repo, app_repo):
    return store.GitHub(token, data_repo, app_repo)


def hub():
    return github(st.secrets["github_token"], st.secrets["data_repo"], st.secrets["app_repo"])


@st.cache_data(ttl=15, show_spinner="기록을 불러오는 중입니다")
def load_board():
    return hub().load()[0]


@st.cache_data(ttl=30, show_spinner=False)
def load_pr(number):
    return hub().pr(number)


@st.cache_data(ttl=30, show_spinner=False)
def load_prs():
    return hub().open_prs()


def refresh():
    for loader in (load_board, load_pr, load_prs):
        loader.clear()


def save(edit, message, done=None):
    """저장하고 화면을 새로 그린다. 실패하면 이유를 보여주고 입력은 남겨 둔다."""
    try:
        with st.spinner("저장하는 중입니다"):
            hub().save(edit, message)
    except BoardError as error:
        st.error(str(error))
        return
    load_board.clear()
    if done:
        st.session_state["done"] = done
    st.rerun()


def choose_name(board):
    """누구인지 고른다. 비밀번호는 하나라서 이름은 서로 믿고 쓴다."""
    me = st.session_state.get("me")
    if me in board["members"]:
        return me
    st.title("물량산출 앱 수정 관리")
    with st.form("name", width=420):
        st.subheader("누구신가요?")
        picked = st.selectbox("이름 고르기", board["members"], index=None, placeholder="목록에서 고르기") if board["members"] else None
        typed = st.text_input("목록에 없으면 새 이름", max_chars=20).strip()
        if st.form_submit_button("시작하기", type="primary"):
            name = typed or picked
            if not name:
                st.error("이름을 고르거나 적어 주세요.")
            else:
                st.session_state["me"] = name
                if name in board["members"]:
                    st.rerun()

                def join(b):
                    if name not in b["members"]:
                        b["members"].append(name)
                        store.add_log(b, "join", f"{name} 님이 팀에 참여했습니다", name)
                save(join, "팀원 참여")
    st.stop()


# ----- 수정사항 -----
@st.dialog("수정사항", width="large")
def edit_change(me, change=None):
    old = change or {"title": "", "desc": "", "items": [], "checks": [], "test": "", "pr": None}
    prs = {p["number"]: p for p in load_prs()}
    numbers = [None, *prs]
    if old["pr"] and old["pr"] not in prs:
        numbers.append(old["pr"])
    with st.form("change"):
        title = st.text_input("제목", old["title"], max_chars=80).strip()
        number = st.selectbox(
            "GitHub PR", numbers, index=numbers.index(old["pr"]),
            format_func=lambda n: "아직 없음" if n is None else f"#{n} {prs[n]['title'] if n in prs else ''}")
        desc = st.text_area("설명", old["desc"], max_chars=2000).strip()
        items = st.text_area("바뀌는 점 (한 줄에 하나씩)", "\n".join(old["items"]))
        checks = st.text_area(
            "확인할 값 (한 줄에 하나씩)", "\n".join(c["text"] for c in old["checks"]),
            placeholder="practice, 층고 3,300 = 8.580㎥ / 59.680㎡")
        test = st.text_input("시험용 사이트 주소", old["test"], placeholder="https://").strip()
        if st.form_submit_button("저장", type="primary"):
            lines = [x.strip() for x in checks.splitlines() if x.strip()]
            if not title:
                st.error("제목을 적어 주세요.")
            elif test and not test.startswith("https://"):
                st.error("시험용 사이트 주소는 https:// 로 시작해야 합니다.")
            else:
                new = {"title": title, "desc": desc, "pr": number, "test": test,
                       "items": [x.strip() for x in items.splitlines() if x.strip()]}
                change_id = change["id"] if change else uuid.uuid4().hex[:8]

                def write(b):
                    target = b["changes"].get(change_id)
                    if change and not target:
                        raise BoardError("다른 팀원이 이미 삭제한 수정사항입니다.")
                    if not target:
                        target = b["changes"][change_id] = {
                            "id": change_id, "by": me, "at": store.now(), "rev": 1, "status": "open",
                            "checks": [], "votes": {}, "comments": []}
                    before = {c["text"]: c for c in target["checks"]}
                    if change and lines != [c["text"] for c in target["checks"]]:
                        target["rev"] += 1  # 확인할 값이 바뀌면 시험과 동의를 다시 받는다
                    target.update(new, checks=[before.get(x, {"text": x}) for x in lines])
                    store.add_log(b, "edit", "내용을 고쳤습니다" if change else "수정사항을 올렸습니다", me, target)
                st.session_state["pick"] = change_id
                save(write, "수정사항 저장", "저장했습니다.")
    if change and not change.get("status") == "applied":
        with st.popover("이 수정사항 삭제"):
            st.write("동의와 의견도 함께 사라집니다.")
            if st.button("삭제합니다"):
                def remove(b):
                    if gone := b["changes"].pop(change["id"], None):
                        store.add_log(b, "edit", "수정사항을 삭제했습니다", me, gone)
                save(remove, "수정사항 삭제", "삭제했습니다.")


def edit_one(change_id, work):
    """기록에서 수정사항 하나를 찾아 work로 고치는 함수를 만든다."""
    def run(b):
        if change_id not in b["changes"]:
            raise BoardError("다른 팀원이 이미 삭제한 수정사항입니다.")
        work(b, b["changes"][change_id])
    return run


def show_change(board, change, pr, state, me):
    cid, key = change["id"], state["key"]
    st.subheader(esc(change["title"]))
    if change["desc"]:
        st.markdown(esc(change["desc"]))
    st.caption(f"{esc(change['by'])} · {when(change['at'])}")
    with st.container(horizontal=True):
        if change["test"]:
            st.link_button("시험용 사이트 열기", change["test"], type="primary")
        if pr:
            st.link_button(f"GitHub PR #{pr['number']}", pr["url"])
        if st.button("고치기", key="edit"):
            edit_change(me, change)

    details = [when(change["at"]), f"확인값 {len(change['checks']) - state['left']}/{len(change['checks'])}",
               f"{len(state['yes'])}명", "완료" if state["applied"] else "지금 가능" if state["ready"] else "대기"]
    for i, (box, name, detail) in enumerate(zip(st.columns(4), store.STAGES, details)):
        with box.container(border=True):
            st.markdown(f":primary[**{name}**]" if i == state["step"] else f"**{name}**" if i < state["step"] else name)
            st.caption(esc(detail))

    if change["items"]:
        st.markdown("**무엇이 바뀌나요**\n\n" + "\n".join(f"- {esc(x)}" for x in change["items"]))

    st.markdown("**시험할 때 확인할 값**")
    if not change["checks"]:
        st.caption("정해 둔 확인값이 없습니다.")
    for i, check in enumerate(change["checks"]):
        on = check.get("key") == key
        ticked = st.checkbox(
            esc(check["text"]) + (f"  \n:gray[{esc(check['by'])} 확인 · {when(check['at'])}]" if on else ""),
            value=on, key=f"check-{cid}-{i}-{key}-{on}", disabled=state["applied"])
        if ticked != on:
            def tick(b, c, text=check["text"], ticked=ticked):
                for x in c["checks"]:
                    if x["text"] == text:
                        x.update(key=key if ticked else "", by=me, at=store.now())
                store.add_log(b, "check", ("확인했습니다: " if ticked else "확인을 취소했습니다: ") + text, me, c)
            save(edit_one(cid, tick), "확인값 표시")

    st.markdown("**팀원 동의**")
    for name in board["members"]:
        vote = state["votes"].get(name)
        if vote:
            st.markdown(f"{esc(name)} · **{'동의' if vote['v'] == 'yes' else '수정 요청'}** :gray[{when(vote['at'])}]"
                        + (f"  \n{esc(vote['note'])}" if vote["note"] else ""))
        else:
            st.markdown(f"{esc(name)} · :gray[아직 답하지 않음]")
    if not state["applied"]:
        with st.form(f"vote-{cid}", clear_on_submit=True, border=False):
            note = st.text_input("메모", placeholder="수정 요청이면 이유를 적어 주세요", max_chars=300).strip()
            with st.container(horizontal=True):
                yes = st.form_submit_button("동의합니다", type="primary")
                no = st.form_submit_button("수정이 필요합니다")
        if no and not note:
            st.error("어떤 점을 고쳐야 하는지 메모에 적어 주세요.")
        elif yes or no:
            def vote_now(b, c):
                c["votes"][me] = {"v": "yes" if yes else "no", "note": note, "at": store.now(), "key": key}
                store.add_log(b, "yes" if yes else "no", "동의했습니다" if yes else f"수정을 요청했습니다: {note}", me, c)
            save(edit_one(cid, vote_now), "동의 표시", "표시했습니다.")

    with st.container(border=True):
        if state["applied"]:
            by, at = change.get("applied_by"), change.get("applied_at") or (pr or {}).get("merged_at", "")
            st.markdown(f"**적용했습니다** :gray[{esc(by) + ' · ' if by else ''}{when(at)}]")
            if change.get("status") != "applied":
                st.caption("GitHub에서 직접 합친 수정입니다. 아직 타임라인에 없습니다.")
                if st.button("타임라인에 남기기"):
                    save(lambda b: store.mark_applied(b, cid, me, "GitHub에서 합쳐 적용했습니다"), "적용 기록")
        elif state["ready"]:
            st.markdown("**동의를 받았습니다. 적용할 수 있습니다**")
            if state["no"]:
                st.warning(f"수정 요청이 {len(state['no'])}건 있습니다. 적용하기 전에 먼저 확인해 주세요.")
            with st.popover("실제 사이트에 적용하기", type="primary"):
                st.write(f"PR #{pr['number']}을 {store.BASE}에 합칩니다. 몇 분 뒤 실제 사이트가 바뀝니다.")
                if st.button("네, 적용합니다", type="primary"):
                    try:
                        with st.spinner("적용하는 중입니다"):
                            store.apply_change(hub(), cid, me)
                        st.session_state["done"] = "적용했습니다. 몇 분 뒤 실제 사이트에서 확인해 주세요."
                    except BoardError as error:
                        st.session_state["fail"] = str(error)
                    refresh()
                    st.rerun()  # 성공하든 실패하든 최신 상태를 다시 보여준다
        else:
            st.markdown("**아직 적용할 수 없습니다**")
            st.caption("남은 일: " + ", ".join(state["need"]))

    st.markdown("**의견**")
    for comment in change["comments"]:
        st.markdown(f"{esc(comment['text'])}  \n:gray[{esc(comment['by'])} · {when(comment['at'])}]")
    with st.form(f"talk-{cid}", clear_on_submit=True, border=False):
        text = st.text_area("의견 쓰기", max_chars=1000, height=80).strip()
        if st.form_submit_button("남기기") and text:
            def talk(b, c):
                c["comments"].append({"by": me, "at": store.now(), "text": text})
                store.add_log(b, "comment", f"의견: {text}", me, c)
            save(edit_one(cid, talk), "의견")


def show_board(board, me):
    if st.button("수정사항 올리기", type="primary"):
        edit_change(me)
    changes = sorted(board["changes"].values(), key=lambda c: c["at"], reverse=True)
    if not changes:
        st.info("올라온 수정사항이 없습니다. '수정사항 올리기'로 첫 수정사항을 올려 주세요.")
        return
    prs, states = {}, {}
    for change in changes:
        prs[change["id"]] = load_pr(change["pr"]) if change["pr"] else None
        states[change["id"]] = store.status(change, board["members"], prs[change["id"]])
    left, right = st.columns([1, 3], gap="large")
    with left:
        kind = st.segmented_control("보기", ["진행 중", "적용됨", "전체"], default="진행 중") or "전체"
        shown = [c for c in changes if kind == "전체" or states[c["id"]]["applied"] == (kind == "적용됨")]
        if not shown:
            st.caption("해당하는 수정사항이 없습니다.")
            return
        ids = [c["id"] for c in shown]
        wanted = st.session_state.get("pick")
        picked = st.radio(
            "수정사항", ids, index=ids.index(wanted) if wanted in ids else 0,
            format_func=lambda i: esc(board["changes"][i]["title"]),
            captions=[f"{states[i]['label']} · 동의 {len(states[i]['yes'])}명" for i in ids])
        st.session_state["pick"] = picked
    with right:
        show_change(board, board["changes"][picked], prs[picked], states[picked], me)


# ----- 타임라인 -----
@st.dialog("타임라인 기록")
def edit_entry(me, entry=None):
    at = datetime.fromisoformat(entry["at"].replace("Z", "+00:00")).astimezone(store.KST) if entry else datetime.now(store.KST)
    with st.form("entry"):
        text = st.text_area("내용", entry["text"] if entry else "", max_chars=1100).strip()
        day = st.date_input("날짜", at.date(), min_value=date(2020, 1, 1))
        hour = st.time_input("시각", clock(at.hour, at.minute), step=60)
        if st.form_submit_button("저장", type="primary"):
            if not text:
                st.error("내용을 적어 주세요.")
                return
            stamp = datetime.combine(day, hour, store.KST).isoformat(timespec="seconds")

            def write(b):
                if not entry:
                    store.add_log(b, "note", text, me)
                    b["log"][-1]["at"] = stamp
                for x in b["log"]:
                    if entry and x["id"] == entry["id"]:
                        x.update(text=text, edited=True)
                        if (day, hour) != (at.date(), clock(at.hour, at.minute)):
                            x["at"] = stamp
            save(write, "타임라인 고침", "저장했습니다.")


def report(entries):
    """보고서용 Excel 파일. 오래된 기록부터 넣는다."""
    file = BytesIO()
    with pd.ExcelWriter(file, engine="openpyxl") as writer:
        pd.DataFrame(
            [{"날짜": when(x["at"], "%Y-%m-%d"), "내용": x["text"], "수정사항": x["title"], "담당": x["by"]} for x in reversed(entries)],
            columns=["날짜", "내용", "수정사항", "담당"]).to_excel(writer, sheet_name="타임라인", index=False)
        sheet = writer.sheets["타임라인"]
        for letter, width in zip("ABCD", (13, 60, 36, 22)):
            sheet.column_dimensions[letter].width = width
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.data_type = "s"  # 등호로 시작하는 글이 수식으로 실행되지 않게 한다
    return file.getvalue()


def show_timeline(board, me):
    kind = st.segmented_control("보기", ["모든 기록", "주요 기록만", "지운 기록"], default="모든 기록", key="log-kind") or "모든 기록"
    gone = kind == "지운 기록"
    moment = lambda x: datetime.fromisoformat(x["at"].replace("Z", "+00:00"))
    entries = sorted((x for x in board["log"] if bool(x.get("hidden")) == gone and (kind != "주요 기록만" or x["type"] in MAIN)),
                     key=moment, reverse=True)
    with st.container(horizontal=True):
        if st.button("기록 추가"):
            edit_entry(me)
        if entries and not gone:
            st.download_button("보고서용 Excel 받기", report(entries), file_name="수정_타임라인.xlsx", type="primary")
    if not entries:
        st.caption("기록이 없습니다.")
        return
    st.caption("고치거나 지울 기록은 왼쪽 칸에서 고르세요. 표를 고른 뒤 Ctrl+C로 복사할 수도 있습니다.")
    table = pd.DataFrame([{
        "날짜": when(x["at"], "%Y-%m-%d %H:%M"), "내용": x["text"] + (" (고친 기록)" if x.get("edited") else ""),
        "수정사항": x["title"], "담당": x["by"]} for x in entries])
    rows = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun", selection_mode="multi-row",
                        key=f"log-{kind}-{len(entries)}").selection.rows
    chosen = [entries[i] for i in rows if i < len(entries)]
    ids = {x["id"] for x in chosen}

    def hide(value):
        def run(b):
            for x in b["log"]:
                if x["id"] in ids:
                    x["hidden"] = value
        return run

    with st.container(horizontal=True):
        if gone:
            if st.button("되살리기", disabled=not ids):
                save(hide(False), "기록 되살림", "되살렸습니다.")
            with st.popover("완전히 삭제", disabled=not ids):
                st.write(f"{len(ids)}건을 목록에서 없앱니다. 사이트에서는 되살릴 수 없습니다.")
                if st.button("삭제합니다", key="purge"):
                    save(lambda b: b.update(log=[x for x in b["log"] if x["id"] not in ids]), "기록 삭제", "삭제했습니다.")
        else:
            if st.button("고치기", key="edit-log", disabled=len(ids) != 1):
                edit_entry(me, chosen[0])
            if st.button(f"지우기 ({len(ids)})" if ids else "지우기", disabled=not ids):
                save(hide(True), "기록 지움", "지웠습니다. '지운 기록'에서 되살릴 수 있습니다.")


# ----- 화면 -----
login()
try:
    board = load_board()
    me = choose_name(board)
    st.title("물량산출 앱 수정 관리")
    with st.container(horizontal=True, vertical_alignment="center"):
        st.link_button("실제 사이트", LIVE)
        st.link_button("GitHub", f"https://github.com/{st.secrets['app_repo']}")
        if st.button("새로고침"):
            refresh()
            st.rerun()
        with st.popover(f"{me} 님"):
            st.markdown("팀원: " + ", ".join(esc(x) for x in board["members"]))
            if st.button("다른 이름으로 바꾸기"):
                del st.session_state["me"]
                st.rerun()
            who = st.selectbox("명단에서 뺄 팀원", board["members"], index=None, placeholder="고르기")
            if st.button("명단에서 빼기", disabled=not who):
                def leave(b):
                    b["members"] = [x for x in b["members"] if x != who]
                    store.add_log(b, "join", f"{who} 님을 명단에서 뺐습니다", me)
                save(leave, "팀원 빼기")
    if done := st.session_state.pop("done", None):
        st.toast(done)
    if fail := st.session_state.pop("fail", None):
        st.error(fail)
    first, second, third = st.tabs(["관리판", "타임라인", "팀원 가이드"])
    with first:
        show_board(board, me)
    with second:
        show_timeline(board, me)
    with third:
        st.markdown((Path(__file__).parent / "guide.md").read_text(encoding="utf-8"))
except BoardError as error:
    st.error(str(error))
    if st.button("다시 시도"):
        refresh()
        st.rerun()
