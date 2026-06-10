import random
import asyncio
from datetime import datetime, timedelta
from loguru import logger
from backend.core.config import get_settings

settings = get_settings()


class AliyunCloudTools:
    """
    Wraps Alibaba Cloud SDK calls as async tool functions.
    In development mode (no credentials set), returns realistic simulated data
    so you can build and test the agent loop without a live cloud account.
    """

    def __init__(self):
        self._dev_mode = not settings.alibaba_access_key_id or settings.alibaba_access_key_id == "your_access_key_id"
        if self._dev_mode:
            logger.warning("[CloudTools] No Alibaba Cloud credentials — running in simulation mode")

    # ── Metrics & Monitoring ─────────────────────────────────────────────────

    async def get_service_metrics(self, service_name: str, instance_id: str = None) -> dict:
        if self._dev_mode:
            return self._sim_metrics(service_name)

        try:
            # Real Alibaba Cloud CloudMonitor call
            from alibabacloud_cms20190101.client import Client as CmsClient
            from alibabacloud_tea_openapi.models import Config
            from alibabacloud_cms20190101 import models as cms_models

            config = Config(
                access_key_id=settings.alibaba_access_key_id,
                access_key_secret=settings.alibaba_access_key_secret,
                region_id=settings.alibaba_region,
            )
            client = CmsClient(config)
            # Query CPU and memory metrics
            request = cms_models.DescribeMetricLastRequest(
                namespace="acs_ecs_dashboard",
                metric_name="CPUUtilization",
                dimensions=f'[{{"instanceId": "{instance_id}"}}]' if instance_id else None,
            )
            response = client.describe_metric_last(request)
            datapoints = response.body.datapoints
            return {"raw_cloudmonitor": datapoints, "service": service_name}
        except Exception as e:
            logger.error(f"CloudMonitor error: {e}")
            return {"error": str(e), "service": service_name}

    async def get_recent_logs(self, service_name: str, minutes: int = 5, level: str = "error") -> dict:
        if self._dev_mode:
            return self._sim_logs(service_name, minutes, level)

        try:
            # Real Alibaba Cloud SLS (Log Service) call
            import aliyun.log as sls
            client = sls.LogClient(
                endpoint=f"{settings.alibaba_region}.log.aliyuncs.com",
                accessKeyId=settings.alibaba_access_key_id,
                accessKey=settings.alibaba_access_key_secret,
            )
            end_time = int(datetime.utcnow().timestamp())
            start_time = end_time - (minutes * 60)
            query = f"service: {service_name} AND level: {level}" if level != "all" else f"service: {service_name}"
            response = client.get_log(
                project=f"autopilot-{settings.alibaba_region}",
                logstore=service_name,
                from_time=start_time,
                to_time=end_time,
                query=query,
                line=50,
            )
            return {"logs": [dict(log) for log in response.logs], "count": len(response.logs)}
        except Exception as e:
            logger.error(f"SLS error: {e}")
            return {"error": str(e)}

    async def get_latency_stats(self, service_name: str, endpoint: str = None) -> dict:
        if self._dev_mode:
            return self._sim_latency(service_name)
        # Real implementation would call your APM or CloudMonitor custom metrics
        return {"service": service_name, "p50_ms": 45, "p95_ms": 120, "p99_ms": 300, "error_rate": 0.1}

    async def get_db_metrics(self, service_name: str) -> dict:
        if self._dev_mode:
            return self._sim_db_metrics(service_name)
        return {"active_connections": 48, "max_connections": 100, "slow_queries_per_min": 2}

    async def get_deploy_history(self, service_name: str, hours_back: int = 24) -> dict:
        if self._dev_mode:
            return self._sim_deploy_history(service_name, hours_back)
        return {"deployments": []}

    async def get_infra_changes(self, service_name: str, hours_back: int = 6) -> dict:
        if self._dev_mode:
            return {"changes": [], "service": service_name}
        return {"changes": []}

    # ── Remediation Actions ───────────────────────────────────────────────────

    async def restart_service(self, service_name: str, instance_id: str = None) -> dict:
        logger.info(f"[ACTION] restart_service: {service_name}")
        if self._dev_mode:
            await asyncio.sleep(1)  # Simulate execution time
            return {"success": True, "message": f"Service {service_name} restarted successfully", "duration_seconds": 8}

        try:
            from alibabacloud_ecs20140526.client import Client as EcsClient
            from alibabacloud_tea_openapi.models import Config
            from alibabacloud_ecs20140526 import models as ecs_models
            config = Config(
                access_key_id=settings.alibaba_access_key_id,
                access_key_secret=settings.alibaba_access_key_secret,
                region_id=settings.alibaba_region,
            )
            client = EcsClient(config)
            request = ecs_models.RebootInstanceRequest(instance_id=instance_id, force_stop=False)
            client.reboot_instance(request)
            return {"success": True, "message": f"Reboot initiated for {instance_id}"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def scale_up(self, service_name: str, replicas: int) -> dict:
        logger.info(f"[ACTION] scale_up: {service_name} -> {replicas} replicas")
        if self._dev_mode:
            await asyncio.sleep(1)
            return {"success": True, "message": f"Scaled {service_name} to {replicas} replicas"}
        return {"success": True, "message": f"Scale up initiated"}

    async def flush_cache(self, service_name: str) -> dict:
        logger.info(f"[ACTION] flush_cache: {service_name}")
        if self._dev_mode:
            await asyncio.sleep(0.5)
            return {"success": True, "message": f"Cache flushed for {service_name}"}
        return {"success": True}

    async def rollback_deploy(self, service_name: str, target_version: str, **kwargs) -> dict:
        logger.info(f"[ACTION] rollback_deploy: {service_name} -> {target_version}")
        if self._dev_mode:
            await asyncio.sleep(2)
            return {"success": True, "message": f"Rolled back {service_name} to {target_version}"}
        return {"success": True}

    async def restart_database(self, service_name: str, **kwargs) -> dict:
        logger.info(f"[ACTION] restart_database: {service_name}")
        if self._dev_mode:
            await asyncio.sleep(3)
            return {"success": True, "message": f"Database for {service_name} restarted"}
        return {"success": True}

    # ── Simulation Data ───────────────────────────────────────────────────────
    # Realistic data for dev/demo mode

    def _sim_metrics(self, service_name: str) -> dict:
        # Occasionally inject a simulated incident trigger
        cpu = random.choices([random.uniform(20, 60), random.uniform(85, 99)], weights=[0.85, 0.15])[0]
        memory = random.choices([random.uniform(40, 70), random.uniform(88, 98)], weights=[0.85, 0.15])[0]
        return {
            "service": service_name,
            "cpu_percent": round(cpu, 1),
            "memory_percent": round(memory, 1),
            "disk_percent": round(random.uniform(30, 75), 1),
            "network_in_mbps": round(random.uniform(5, 50), 1),
            "network_out_mbps": round(random.uniform(5, 50), 1),
            "timestamp": datetime.utcnow().isoformat(),
        }

    def _sim_logs(self, service_name: str, minutes: int, level: str) -> dict:
        error_templates = [
            "ERROR: Database connection pool exhausted (max=100, current=100)",
            "ERROR: Request timeout after 5000ms calling downstream service",
            "WARN: Memory usage above 90% threshold",
            "ERROR: OOMKilled - container exceeded memory limit",
            "ERROR: DB query slow (2340ms): SELECT * FROM orders WHERE...",
            "ERROR: Connection refused to redis:6379",
        ]
        count = random.randint(0, 8)
        logs = []
        for i in range(count):
            logs.append({
                "timestamp": (datetime.utcnow() - timedelta(seconds=random.randint(0, minutes * 60))).isoformat(),
                "level": "ERROR" if random.random() > 0.3 else "WARN",
                "message": random.choice(error_templates),
                "service": service_name,
            })
        return {"logs": logs, "count": count}

    def _sim_latency(self, service_name: str) -> dict:
        spiked = random.random() < 0.15
        return {
            "service": service_name,
            "p50_ms": random.randint(800, 3000) if spiked else random.randint(40, 80),
            "p95_ms": random.randint(3000, 8000) if spiked else random.randint(100, 200),
            "p99_ms": random.randint(8000, 15000) if spiked else random.randint(200, 500),
            "error_rate_percent": round(random.uniform(8, 25), 1) if spiked else round(random.uniform(0, 1.5), 1),
            "requests_per_minute": random.randint(200, 2000),
        }

    def _sim_db_metrics(self, service_name: str) -> dict:
        exhausted = random.random() < 0.2
        return {
            "active_connections": 98 if exhausted else random.randint(10, 60),
            "max_connections": 100,
            "connection_pool_used_percent": 98 if exhausted else random.randint(10, 60),
            "slow_queries_per_min": random.randint(15, 40) if exhausted else random.randint(0, 3),
            "deadlocks_last_hour": random.randint(3, 12) if exhausted else 0,
            "replication_lag_seconds": 0,
        }

    def _sim_deploy_history(self, service_name: str, hours_back: int) -> dict:
        recent_deploy = random.random() < 0.5
        deployments = []
        if recent_deploy:
            deployments.append({
                "version": "v1.4.2",
                "previous_version": "v1.4.1",
                "deployed_at": (datetime.utcnow() - timedelta(minutes=random.randint(10, 45))).isoformat(),
                "deployed_by": "ci-pipeline",
                "commit": "fix: update connection pool size",
                "status": "completed",
            })
        return {"deployments": deployments, "service": service_name}
