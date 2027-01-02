"""Mini App: first-time setup. The steps, their texts and the work are those of the chat (/setup)."""

from __future__ import annotations

from core import qbt_setup
from core.auth import Role
from core.miniapp_auth import AppSession
from handlers.features.setup_wizard import PHASES, SetupError
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase


class SetupSection(SectionBase):
    ROUTES: Routes = {("GET", "setup"): (Role.ADMIN, "_setup_view"), ("POST", "setup"): (Role.ADMIN, "_setup_action")}

    def _setup_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r, t = self._r, self._r._tr.t
        job = r._setup_data()["job"]
        parts = PHASES if job["what"] == "qbt" else PHASES[:1]
        out: Reply = {"job": {**job, "parts": [t(f"su_ph_{p}") for p in parts], "at": parts.index(job["phase"]) if job["phase"] in parts else 0}, "new": r._setup_shown(sess.uid)}
        if job["running"]:   # asked every few seconds meanwhile
            return out
        state, prot = r._setup_qbt_state(), r._setup_protected()
        done = [s[0] for s in r._setup_steps(state)][1:]
        ssh = r._computer.ssh.backend()
        return {**out, "state": state, "done": dict(zip(("qbt", "path", "pc", "term", "prot"), done, strict=True)), "path": str(r._default_save_path or ""),
                "folders": r._setup_folders(), "protects": r._setup_protect_items(),
                "text": {"qbt": self._plain(r._setup_qbt_text(state)), "notice": self._plain(t("su_notice")), "path": self._plain(t("su_folder_pick")),
                         "pc": self._plain(t("su_pc_done" if ssh else "su_pc_need")), "prot": self._plain(t("su_prot_on" if prot else "su_prot_intro"))},
                "opkg": state != "unsupported"}

    def _setup_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r, act = self._r, args.get("a")
        if act == "seen":
            r._setup_data()["shown"] = {}
            return {"ok": True}
        if act not in ("qbt", "ssh", "path", "prot"):
            raise ApiError(400, "bad_request")
        self._need_pin(sess)
        if act == "prot":
            r._setup_protect()
            self._audit(sess, "setup-protect")
            return {"ok": True}
        path, password = str(args.get("path") or ""), str(args.get("password") or "")
        if act == "path" or act == "qbt" and path:   # only the places the page offered
            if path not in [f["path"] for f in r._setup_folders()]:
                raise ApiError(400, "field", field="path")
        if act == "path":
            try:
                r._setup_set_folder(path)
            except SetupError as exc:
                raise ApiError(409, "failed", msg=str(exc)[:200]) from exc
            self._audit(sess, "setup-path", detail=path)
            return {"ok": True}
        if password and not qbt_setup.valid_password(password):
            raise ApiError(400, "field", field="password")
        r._mask_secret(password)
        if not r._setup_begin(act):
            raise ApiError(409, "busy")
        uid = sess.uid
        self._thread(lambda: r._setup_work(uid, r._setup_ssh if act == "ssh" else lambda phase: r._setup_qbt(uid, path, password, phase)))
        return {"ok": True}
