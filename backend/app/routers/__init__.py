"""业务路由汇总：规则包治理路由优先，通用资源路由按模块 key 分派。

``ROUTERS`` 保持「路由模块」列表约定（``app.main`` 以 ``module.router`` 注册）；
顺序很重要：``rule_packages`` 前缀 ``/api/rule-packages`` 下有集合根路径，
若放在 ``resource`` 之后，GET /api/rule-packages 会被 /api/{module} 抢先匹配。
"""
from __future__ import annotations

from app.routers import resource, rule_packages

ROUTERS = [rule_packages, resource]
