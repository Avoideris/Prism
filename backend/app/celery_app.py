"""Celery 应用：异步执行调度。"""
from celery import Celery

from app.config import settings

celery_app = Celery(
    "atp",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="Asia/Shanghai",
    enable_utc=False,
    task_track_started=True,
    task_time_limit=3600,  # 单任务 1 小时超时
)


@celery_app.task(name="tasks.run_execution")
def run_execution_task(execution_id: int) -> dict:
    """异步执行用例/套件任务。

    实际实现应：
    1. 查询 ExecutionRecord 及其目标（用例/套件）
    2. 组装环境变量、前置条件
    3. 调用 runner 执行并收集结果
    4. 生成 Allure 结果、更新记录状态
    5. 触发通知
    """
    # MVP 骨架：返回占位结果
    return {"execution_id": execution_id, "status": "done"}
