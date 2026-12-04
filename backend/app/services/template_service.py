"""解析模板服务（工作区）。

模板 = "按什么结构把原文整理成解析结果"。工作区里 AI 会**自动匹配**最合适的模板，
再按模板生成解析结果；模板本身支持手动新增 / 编辑 / 删除。
"""

from __future__ import annotations

from typing import Any

from app.core.db import get_db
from app.core.vault import now_iso

# 默认模板库挪到独立模块（v71w）—— 8 个模板带注释，本文件放不下
# （`frontend_structure_test.py` 只管前端，但项目对单文件体量有整体约束）。
from app.services.default_templates import DEFAULT_TEMPLATES  # noqa: E402

#: 模板库版本。改了 `default_templates.py` 就把它 +1 ——
#: `seed_defaults` 会把**仍是 system 来源**的旧模板升级到这个版本。
#:
#: 为什么需要版本：`seed_defaults` 原逻辑是"同名已存在就跳过"，
#: 于是老用户永远看不到新版模板（库里躺着的还是 v1 那三个）。
#: 用户改过的模板（source=user）绝不动 —— 那是他的东西。
TEMPLATES_VERSION = 2


class TemplateService:
    """解析模板的增删改查。"""

    def list(self) -> list[dict[str, Any]]:
        db = get_db()
        rows = db.query(
            "SELECT id, name, description, body, source, created_at, updated_at "
            "FROM parse_templates ORDER BY id ASC"
        )
        return [dict(r) for r in rows]

    def get(self, template_id: int) -> dict[str, Any] | None:
        db = get_db()
        row = db.query_one(
            "SELECT id, name, description, body, source, created_at, updated_at "
            "FROM parse_templates WHERE id = ?",
            (template_id,),
        )
        return dict(row) if row else None

    def get_by_name(self, name: str) -> dict[str, Any] | None:
        db = get_db()
        row = db.query_one(
            "SELECT id, name, description, body, source, created_at, updated_at "
            "FROM parse_templates WHERE name = ?",
            (name,),
        )
        return dict(row) if row else None

    def create(
        self,
        name: str,
        body: str,
        description: str = "",
        source: str = "manual",
    ) -> dict[str, Any]:
        name = (name or "").strip()
        body = (body or "").strip()
        if not name:
            raise ValueError("模板名不能为空")
        if not body:
            raise ValueError("模板内容不能为空")

        db = get_db()
        existing = self.get_by_name(name)
        if existing is not None:
            raise ValueError(f"模板「{name}」已存在")

        ts = now_iso()
        db.write(
            lambda conn: conn.execute(
                "INSERT INTO parse_templates(name, description, body, source, "
                "created_at, updated_at) VALUES(?,?,?,?,?,?)",
                (name, description.strip(), body, source, ts, ts),
            )
        )
        created = self.get_by_name(name)
        assert created is not None
        return created

    def update(
        self,
        template_id: int,
        name: str | None = None,
        body: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        current = self.get(template_id)
        if current is None:
            raise KeyError("模板不存在")
        new_name = (name if name is not None else current["name"]).strip()
        new_body = (body if body is not None else current["body"]).strip()
        new_desc = (description if description is not None else current["description"]).strip()
        if not new_name:
            raise ValueError("模板名不能为空")
        if not new_body:
            raise ValueError("模板内容不能为空")

        db = get_db()
        dup = self.get_by_name(new_name)
        if dup is not None and int(dup["id"]) != int(template_id):
            raise ValueError(f"模板「{new_name}」已存在")

        db.write(
            lambda conn: conn.execute(
                "UPDATE parse_templates SET name=?, description=?, body=?, updated_at=? "
                "WHERE id=?",
                (new_name, new_desc, new_body, now_iso(), template_id),
            )
        )
        updated = self.get(template_id)
        assert updated is not None
        return updated

    def delete(self, template_id: int) -> bool:
        db = get_db()
        existing = self.get(template_id)
        if existing is None:
            return False
        db.write(
            lambda conn: conn.execute(
                "DELETE FROM parse_templates WHERE id = ?", (template_id,)
            )
        )
        # 内置模板被用户删掉后不要复活
        if str(existing.get("source")) == "system":
            self._remember_deleted(str(existing.get("name") or ""))
        return True

    def seed_defaults(self, force: bool = False) -> int:
        """补齐/升级默认模板，返回"新增 + 升级"的条数。

        ## v71w（用户 2026-11-30）：「已有模板都不够规范，重写」

        原逻辑是**同名就跳过**，所以老用户升级后看不到新模板 ——
        库里躺着的还是三年前那三个。用户以为"模板没改"。

        现在分三种情况处理：

        | 库里情况 | 动作 |
        |---|---|
        | 没有这个模板 | 新建（`source=system`） |
        | 有、且 `source=system` | **就地更新正文**（内置模板的升级） |
        | 有、且 `source=user` | **绝不动** —— 用户自己改过，那是他的东西 |

        用户删过的内置模板仍跳过（`deleted_templates` 记着），
        不会因为改版又冒出来。

        `force=True` 会把 `source=user` 的也覆盖 —— 只在明确要重置时用。
        """
        created = 0
        for tpl in DEFAULT_TEMPLATES:
            if self._was_deleted(tpl["name"]):
                continue

            existing = self.get_by_name(tpl["name"])
            if existing is None:
                try:
                    self.create(
                        tpl["name"],
                        tpl["body"],
                        tpl["description"],
                        source="system",
                    )
                    created += 1
                except ValueError:
                    continue
                continue

            # 已存在：只有"仍是内置模板"才升级，且正文确实变了才写库
            src = str(existing.get("source") or "")
            if src != "system" and not force:
                continue
            if str(existing.get("body") or "") == tpl["body"] and (
                str(existing.get("description") or "") == tpl["description"]
            ):
                continue
            try:
                self.update(
                    int(existing["id"]),
                    body=tpl["body"],
                    description=tpl["description"],
                )
                created += 1
            except Exception:  # noqa: BLE001 - 单个模板失败不阻断其余
                continue
        return created

    def _was_deleted(self, name: str) -> bool:
        """用户是否删过这个内置模板。"""
        try:
            row = get_db().query_one(
                "SELECT name FROM deleted_templates WHERE name = ?", (name,)
            )
            return row is not None
        except Exception:
            return False

    def _remember_deleted(self, name: str) -> None:
        try:
            get_db().write(
                lambda conn: conn.execute(
                    "INSERT OR IGNORE INTO deleted_templates(name, deleted_at) VALUES(?, ?)",
                    (name, now_iso()),
                )
            )
        except Exception:
            pass


_service: TemplateService | None = None


def get_template_service() -> TemplateService:
    global _service
    if _service is None:
        _service = TemplateService()
    return _service
