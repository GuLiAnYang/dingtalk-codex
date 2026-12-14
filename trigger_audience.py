"""Resolve DingTalk trigger recipients using the selected enterprise directory."""

from collections import OrderedDict
import time


MODES = {"legacy": "原指定私聊", "all": "本企业所有成员", "department": "指定部门直属成员",
         "people": "指定人员", "department_and_people": "部门直属成员及指定人员"}
REFRESH_SECONDS = 300


def valid_user_id(value):
    return (
        isinstance(value, str) and bool(value) and value[0].isalnum()
        and value.isascii() and all(char.isalnum() or char in "._-" for char in value)
    )


def display_name(value):
    name = value.strip() if isinstance(value, str) else ""
    return name if name.isprintable() else ""


def read_audience(raw):
    mode = raw.pop("trigger_mode", "legacy")
    departments = raw.pop("trigger_departments", [])
    users = raw.pop("trigger_users", [])
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("trigger_mode 必须为 legacy、all、department、people 或 department_and_people")
    if not isinstance(departments, list) or any(
        not isinstance(department, str) or not department.strip() or department != department.strip()
        for department in departments
    ):
        raise ValueError("trigger_departments 必须是部门路径、名称或 ID 的列表")
    if not isinstance(users, list) or not all(valid_user_id(user) for user in users):
        raise ValueError("trigger_users 必须是企业通讯录 userId 的列表")
    expected = {
        "legacy": (False, False), "all": (False, False), "department": (True, False),
        "people": (False, True), "department_and_people": (True, True),
    }
    if (bool(departments), bool(users)) != expected[mode]:
        raise ValueError("trigger_departments、trigger_users 与所选 trigger_mode 不匹配")
    return mode, tuple(dict.fromkeys(departments)), tuple(dict.fromkeys(users))


class Audience:
    def __init__(self, cfg, employee, dws):
        self.cfg = cfg
        self.dws = dws
        self.owner = employee["userId"]
        self.organization = employee.get("orgName")
        if not isinstance(self.organization, str) or not self.organization.strip():
            raise ValueError("无法确认当前登录的企业")
        self.cache = OrderedDict()
        self.members = frozenset()
        self.member_names = ()
        self.members_expires = 0.0

    async def department_id(self, selector):
        if selector.isascii() and selector.isdecimal():
            ids = [int(selector)]
        else:
            name = selector.rsplit("-", 1)[-1]
            data = await self.dws("contact", "dept", "search", "--keyword", name)
            rows = data.get("deptList")
            if data.get("hasMore") is not False or not isinstance(rows, list):
                raise ValueError("部门搜索结果不完整，请改用完整路径或部门 ID")
            # 搜索结果的名称可能带高亮标记或父部门，详情回执才用于精确匹配。
            ids = sorted({row["deptId"] for row in rows
                          if isinstance(row, dict) and type(row.get("deptId")) is int})
        matches = []
        for department_id in ids:
            data = await self.dws("contact", "dept", "get-info", "--dept", str(department_id))
            info = data.get("result")
            if isinstance(info, dict) and info.get("deptId") == department_id and (
                selector == str(department_id)
                or selector in (info.get("deptPathName"), info.get("deptName"))
            ):
                matches.append(department_id)
        if len(matches) != 1:
            raise ValueError("无法唯一匹配部门，请填写完整部门路径或 ID")
        return matches[0]

    async def refresh(self):
        members = set(self.cfg.trigger_users)
        names = {}
        department_ids = [await self.department_id(dept) for dept in self.cfg.trigger_departments]
        if department_ids:
            data = await self.dws("contact", "dept", "list-members", "--depts",
                                  ",".join(str(dept) for dept in sorted(set(department_ids))))
            rows = data.get("deptUserList")
            if not isinstance(rows, list) or data.get("hasMore"):
                raise ValueError("部门成员名单不完整")
            for row in rows:
                info = row.get("userInfo") if isinstance(row, dict) else None
                user_id = info.get("userId") if isinstance(info, dict) else None
                if not valid_user_id(user_id):
                    raise ValueError("部门成员身份格式无效")
                members.add(user_id)
                if name := display_name(info.get("name")):
                    names[user_id] = name
        members.discard(self.owner)
        names.pop(self.owner, None)
        names.update(await self.lookup_names(members - names.keys()))
        self.members = frozenset(members)
        self.member_names = tuple(sorted(names.values()))
        self.members_expires = time.monotonic() + REFRESH_SECONDS + 15
        return self.members

    async def lookup_names(self, user_ids):
        if not user_ids:
            return {}
        try:
            data = await self.dws("contact", "user", "get", "--ids", ",".join(sorted(user_ids)))
        except (OSError, RuntimeError, ValueError, TimeoutError):
            return {}
        rows = data.get("result")
        if not isinstance(rows, list):
            return {}
        names = {}
        for row in rows:
            employee = row.get("orgEmployeeModel") if isinstance(row, dict) else None
            if not isinstance(employee, dict) or employee.get("orgName") != self.organization:
                continue
            user_id = employee.get("orgUserId")
            if isinstance(user_id, str) and user_id in user_ids and (name := display_name(employee.get("orgUserName"))):
                names[user_id] = name
        return names

    async def sender_user_id(self, sender):
        cached = self.cache.get(sender)
        if cached and cached[0] > time.monotonic():
            self.cache.move_to_end(sender)
            return cached[1]
        data = await self.dws("contact", "user", "get-by-open-dingtalk-id",
                              "--open-dingtalk-id", sender)
        user_id = data.get("user_id")
        if not valid_user_id(user_id) or user_id == self.owner:
            return None
        data = await self.dws("contact", "user", "get", "--ids", user_id)
        rows = data.get("result")
        if not isinstance(rows, list):
            raise ValueError("通讯录用户回执无效")
        if not any(
            employee.get("orgUserId") == user_id and employee.get("orgName") == self.organization
            for row in rows if isinstance(row, dict)
            for employee in (row.get("orgEmployeeModel"),) if isinstance(employee, dict)
        ):
            return None
        self.cache[sender] = (time.monotonic() + REFRESH_SECONDS, user_id)
        self.cache.move_to_end(sender)
        if len(self.cache) > 256:
            self.cache.popitem(last=False)
        return user_id

    def permits(self, user_id):
        return bool(user_id) and (
            self.cfg.trigger_mode == "all"
            or (time.monotonic() < self.members_expires and user_id in self.members)
        )
