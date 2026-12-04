"""画像版本链与学习证据持久化仓库。

提供统一存储协议 `ProfileStoreProtocol` 及基于 Python 标准库 sqlite3 的默认实现
`SQLiteProfileVersionStore`，字段、状态约束、唯一键与防混杂校验与
LearnHouse V2 PostgreSQL `ea.evidence_event`、`ea.profile_version` 保持 1:1 对齐。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import threading
from typing import Any, Optional, Protocol, runtime_checkable
import uuid

from .ingestion import IngestedEventBundle, to_ea_state
from .run_store import fingerprint


class VersionConflictError(RuntimeError):
    """乐观锁 CAS 版本冲突异常（等价于 HTTP 409）。"""


class IdempotencyConflictError(RuntimeError):
    """同一幂等键对应不同业务输入哈希的冲突异常（等价于 HTTP 409）。"""


class ProvenanceIsolationError(ValueError):
    """数据来源隔离或证据生命周期校验失败异常。"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


@runtime_checkable
class ProfileStoreProtocol(Protocol):
    """研究内容二与上下游模块统一依赖的持久化存储抽象协议。"""

    def record_event(self, bundle: IngestedEventBundle) -> dict[str, Any]: ...

    def commit_profile_version(
        self,
        *,
        org_id: str,
        course_id: str,
        student_id: str,
        trigger_type: str,
        trigger_event_key: str,
        method_kind: str,
        capability_status: str,
        method_version: str,
        provenance: str,
        profile_snapshot: dict[str, Any],
        states: dict[str, Any],
        research_fields: Optional[dict[str, Any]] = None,
        evidence_ids: Optional[list[str]] = None,
        trigger_grade_id: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> dict[str, Any]: ...

    def invalidate_current_version(
        self,
        *,
        org_id: str,
        course_id: str,
        student_id: str,
        reason: str,
        operator_id: str,
        trigger_event_key: Optional[str] = None,
    ) -> Optional[dict[str, Any]]: ...

    def get_current_profile(self, org_id: str, course_id: str, student_id: str) -> Optional[dict[str, Any]]: ...

    def get_latest_version(self, org_id: str, course_id: str, student_id: str) -> Optional[dict[str, Any]]: ...

    def list_versions(self, org_id: str, course_id: str, student_id: str) -> list[dict[str, Any]]: ...

    def get_active_evidences(
        self,
        org_id: str,
        course_id: str,
        student_id: str,
        *,
        provenance_filter: Optional[str] = None,
    ) -> list[dict[str, Any]]: ...


_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS learning_events (
    org_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    course_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK (provenance IN ('real','demo','manual_example','simulated')),
    source_event_key TEXT NOT NULL,
    event_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    provenance_meta_json TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (org_id, event_id),
    UNIQUE (org_id, source_event_key)
);

CREATE TABLE IF NOT EXISTS evidence_events (
    evidence_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    course_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('effective_grade','consented_note','observation')),
    provenance TEXT NOT NULL CHECK (provenance IN ('real','demo','manual_example','simulated')),
    judgment_source TEXT NOT NULL CHECK (judgment_source IN ('rule','model','teacher','self_report')),
    evidence_kind TEXT NOT NULL CHECK (evidence_kind IN ('code_submission','boolean_choice','teacher_grade','tool_observation')),
    lifecycle_status TEXT NOT NULL CHECK (lifecycle_status IN ('active','superseded','revoked')),
    source_event_key TEXT NOT NULL,
    supersedes_evidence_id TEXT,
    knowledge_point_ids_json TEXT NOT NULL,
    packet_json TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    invalidated_at TEXT,
    invalidation_json TEXT,
    UNIQUE (org_id, source_event_key)
);
CREATE INDEX IF NOT EXISTS ix_evidence_student
    ON evidence_events(org_id, course_id, student_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS ix_evidence_record
    ON evidence_events(org_id, course_id, student_id, record_id);

CREATE TABLE IF NOT EXISTS profile_versions (
    version_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    course_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    previous_version_id TEXT UNIQUE,
    trigger_type TEXT NOT NULL CHECK (trigger_type IN ('grade_effective','grade_corrected','note_evidence','consent_revoked','rebuild')),
    trigger_event_key TEXT NOT NULL,
    trigger_grade_id TEXT,
    method_kind TEXT NOT NULL CHECK (method_kind IN ('rule_statistics','research_prototype')),
    capability_status TEXT NOT NULL CHECK (capability_status IN ('connected','not_connected','unvalidated')),
    method_version TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK (provenance IN ('real','demo','manual_example','simulated','mixed')),
    status TEXT NOT NULL CHECK (status IN ('active','invalidated','superseded')),
    is_current INTEGER NOT NULL CHECK (is_current IN (0, 1)),
    evidence_manifest_json TEXT NOT NULL,
    states_json TEXT NOT NULL,
    research_fields_json TEXT NOT NULL,
    profile_snapshot_json TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    profile_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (org_id, course_id, student_id, version),
    UNIQUE (org_id, course_id, student_id, trigger_event_key, method_version),
    CHECK ((version = 1 AND previous_version_id IS NULL) OR (version > 1 AND previous_version_id IS NOT NULL)),
    CHECK (method_kind <> 'rule_statistics' OR research_fields_json = '{}')
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_profile_current
    ON profile_versions(org_id, course_id, student_id) WHERE is_current = 1;
CREATE UNIQUE INDEX IF NOT EXISTS uq_profile_root
    ON profile_versions(org_id, course_id, student_id) WHERE previous_version_id IS NULL;

CREATE TABLE IF NOT EXISTS profile_invalidations (
    invalidation_id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES profile_versions(version_id),
    org_id TEXT NOT NULL,
    course_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    trigger_event_key TEXT,
    operator_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    invalidated_at TEXT NOT NULL
);
"""


class SQLiteProfileVersionStore:
    """基于 SQLite 的学生画像版本链与证据生命周期持久化仓库。"""

    def __init__(self, db_path: str | Path = ':memory:'):
        self.db_path = str(db_path)
        if self.db_path != ':memory:':
            p = Path(self.db_path)
            p.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        if self.db_path != ':memory:':
            self.conn.execute('PRAGMA journal_mode=WAL')
            self.conn.execute('PRAGMA synchronous=FULL')
        self.conn.executescript(_SCHEMA_SQL)

    def __enter__(self) -> 'SQLiteProfileVersionStore':
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if getattr(self, 'conn', None) is not None:
                self.conn.close()
                self.conn = None

    def _run_tx(self, fn):
        """在串行写事务中执行回调，异常自动回滚。"""
        with self._lock:
            self.conn.execute('BEGIN IMMEDIATE')
            try:
                result = fn()
                self.conn.execute('COMMIT')
                return result
            except BaseException:
                self.conn.execute('ROLLBACK')
                raise

    def record_event(self, bundle: IngestedEventBundle) -> dict[str, Any]:
        """事务性摄入学习事件及证据记录，处理幂等重放与旧证据失效/替代。"""
        def _tx():
            now = _utc_now()
            evt = bundle.learning_event
            existing_evt = self.conn.execute(
                'SELECT event_id, event_sha256 FROM learning_events WHERE org_id=? AND source_event_key=?',
                (bundle.org_id, bundle.source_event_key),
            ).fetchone()

            if existing_evt is not None:
                if existing_evt['event_sha256'] != evt['event_sha256']:
                    raise IdempotencyConflictError(f'重复的 source_event_key={bundle.source_event_key} 但事件内容已篡改')
                ev_row = self.conn.execute(
                    'SELECT evidence_id FROM evidence_events WHERE org_id=? AND source_event_key=?',
                    (bundle.org_id, bundle.source_event_key),
                ).fetchone()
                return {
                    'status': 'idempotent_replay',
                    'event_id': existing_evt['event_id'],
                    'evidence_id': ev_row['evidence_id'] if ev_row else None,
                    'invalidated_evidence_ids': [],
                }

            self.conn.execute(
                """INSERT INTO learning_events(
                    org_id, event_id, course_id, student_id, event_type, provenance,
                    source_event_key, event_sha256, payload_json, provenance_meta_json, occurred_at, ingested_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    bundle.org_id,
                    evt['event_id'],
                    bundle.course_id,
                    bundle.student_id,
                    evt['event_type'],
                    bundle.provenance,
                    bundle.source_event_key,
                    evt['event_sha256'],
                    _canonical_json(evt['payload']),
                    _canonical_json(evt['provenance']),
                    evt['timestamp'],
                    now,
                ),
            )

            # 对改分或撤权指向的旧证据执行不可变失效标记
            invalidated_ev_ids: list[str] = []
            supersedes_ev_id: Optional[str] = None
            if bundle.invalidated_record_ids:
                target_status = 'superseded' if bundle.trigger_type == 'grade_corrected' else 'revoked'
                inv_meta = _canonical_json({
                    'reason': evt['payload'].get('reason', bundle.trigger_type),
                    'operator_id': evt['provenance'].get('operator_id', 'system'),
                    'trigger_event_id': evt['event_id'],
                    'invalidated_at': now,
                })
                for rec_id in bundle.invalidated_record_ids:
                    rows = self.conn.execute(
                        """SELECT evidence_id FROM evidence_events
                           WHERE org_id=? AND course_id=? AND student_id=? AND record_id=? AND lifecycle_status='active'""",
                        (bundle.org_id, bundle.course_id, bundle.student_id, rec_id),
                    ).fetchall()
                    for row in rows:
                        ev_id = row['evidence_id']
                        self.conn.execute(
                            """UPDATE evidence_events
                               SET lifecycle_status=?, invalidated_at=?, invalidation_json=?
                               WHERE evidence_id=?""",
                            (target_status, now, inv_meta, ev_id),
                        )
                        invalidated_ev_ids.append(ev_id)
                        if supersedes_ev_id is None:
                            supersedes_ev_id = ev_id

            created_evidence_id: Optional[str] = None
            if bundle.evidence_packet is not None:
                pkt = deepcopy(bundle.evidence_packet)
                created_evidence_id = f'ev_{uuid.uuid4().hex}'
                pkt['evidence_id'] = created_evidence_id
                summary = {
                    'problem_id': pkt.get('problem_id'),
                    'evidence_kind': pkt.get('evidence_kind', 'code_submission'),
                    'effective_grade': pkt.get('effective_grade'),
                    'is_executable_code': bundle.is_executable_code,
                }
                self.conn.execute(
                    """INSERT INTO evidence_events(
                        evidence_id, org_id, course_id, student_id, record_id, source_type,
                        provenance, judgment_source, evidence_kind, lifecycle_status,
                        source_event_key, supersedes_evidence_id, knowledge_point_ids_json,
                        packet_json, summary_json, observed_at, created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        created_evidence_id,
                        bundle.org_id,
                        bundle.course_id,
                        bundle.student_id,
                        pkt['record_id'],
                        bundle.source_type,
                        bundle.provenance,
                        bundle.judgment_source,
                        pkt.get('evidence_kind', 'code_submission'),
                        pkt.get('lifecycle_status', 'active'),
                        bundle.source_event_key,
                        supersedes_ev_id,
                        _canonical_json(list(bundle.knowledge_point_ids)),
                        _canonical_json(pkt),
                        _canonical_json(summary),
                        evt['timestamp'],
                        now,
                    ),
                )

            return {
                'status': 'recorded',
                'event_id': evt['event_id'],
                'evidence_id': created_evidence_id,
                'invalidated_evidence_ids': invalidated_ev_ids,
            }

        return self._run_tx(_tx)

    def _validate_commit_constraints(
        self,
        *,
        org_id: str,
        course_id: str,
        student_id: str,
        method_kind: str,
        provenance: str,
        evidence_ids: list[str],
        states: dict[str, Any],
        research_fields: dict[str, Any],
    ) -> list[dict[str, str]]:
        """执行与 PostgreSQL ea.validate_profile() 触发器对齐的数据库边界验证。"""
        if method_kind == 'rule_statistics' and research_fields:
            raise ProvenanceIsolationError('rule_statistics 模式不允许写入 research_fields')

        # 校验知识状态枚举（兼容 Good/Bad/Unknown 与小写 ea 枚举）
        for _, val in states.items():
            if not isinstance(val, dict) or 'state' not in val:
                raise ProvenanceIsolationError('states 每一项必须为包含 state 字段的字典')
            # 通过映射验证状态合法性，防止非法概率字段伪装状态
            if val['state'] not in ('good', 'bad', 'unknown', 'conflict'):
                to_ea_state(val['state'])

        # 逐条核验引用证据：同归属、活跃且不允许模拟证据混入 real 画像
        manifest: list[dict[str, str]] = []
        for ev_id in evidence_ids:
            ev = self.conn.execute(
                """SELECT evidence_id, org_id, course_id, student_id, provenance, lifecycle_status
                   FROM evidence_events WHERE evidence_id=?""",
                (ev_id,),
            ).fetchone()
            if ev is None or ev['org_id'] != org_id or ev['course_id'] != course_id or ev['student_id'] != student_id:
                raise ProvenanceIsolationError(f'证据不存在或跨学生/跨课程越权引用: {ev_id}')
            if ev['lifecycle_status'] != 'active':
                raise ProvenanceIsolationError(f'已失效或被替代的证据不可进入新有效画像版本: {ev_id}')
            if provenance == 'real' and ev['provenance'] != 'real':
                raise ProvenanceIsolationError(f'来源隔离拦截：real 画像禁止引用 {ev["provenance"]} 来源证据')
            manifest.append({'evidence_id': ev_id})
        return manifest

    def _deserialize_version_row(self, row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
        if row is None:
            return None
        return {
            'version_id': row['version_id'],
            'org_id': row['org_id'],
            'course_id': row['course_id'],
            'student_id': row['student_id'],
            'version': row['version'],
            'previous_version_id': row['previous_version_id'],
            'trigger_type': row['trigger_type'],
            'trigger_event_key': row['trigger_event_key'],
            'trigger_grade_id': row['trigger_grade_id'],
            'method_kind': row['method_kind'],
            'capability_status': row['capability_status'],
            'method_version': row['method_version'],
            'provenance': row['provenance'],
            'status': row['status'],
            'is_current': bool(row['is_current']),
            'evidence_manifest': json.loads(row['evidence_manifest_json']),
            'states': json.loads(row['states_json']),
            'research_fields': json.loads(row['research_fields_json']),
            'profile_snapshot': json.loads(row['profile_snapshot_json']),
            'input_hash': row['input_hash'],
            'profile_sha256': row['profile_sha256'],
            'created_at': row['created_at'],
        }

    def commit_profile_version(
        self,
        *,
        org_id: str,
        course_id: str,
        student_id: str,
        trigger_type: str,
        trigger_event_key: str,
        method_kind: str,
        capability_status: str,
        method_version: str,
        provenance: str,
        profile_snapshot: dict[str, Any],
        states: dict[str, Any],
        research_fields: Optional[dict[str, Any]] = None,
        evidence_ids: Optional[list[str]] = None,
        trigger_grade_id: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> dict[str, Any]:
        """以乐观锁（CAS）和幂等键事务性提交新的不可变画像版本并切换当前有效指针。"""
        research_fields_obj = deepcopy(research_fields or {})
        ev_ids = list(dict.fromkeys(evidence_ids or []))
        input_payload = {
            'trigger_type': trigger_type,
            'trigger_event_key': trigger_event_key,
            'method_kind': method_kind,
            'method_version': method_version,
            'provenance': provenance,
            'evidence_ids': ev_ids,
            'states': states,
            'research_fields': research_fields_obj,
        }
        input_hash = fingerprint(input_payload)

        def _tx():
            # 1. 幂等检查
            dup = self.conn.execute(
                """SELECT * FROM profile_versions
                   WHERE org_id=? AND course_id=? AND student_id=? AND trigger_event_key=? AND method_version=?""",
                (org_id, course_id, student_id, trigger_event_key, method_version),
            ).fetchone()
            if dup is not None:
                if dup['input_hash'] != input_hash:
                    raise IdempotencyConflictError(
                        f'幂等键冲突: trigger_event_key={trigger_event_key} 对应的输入快照不一致'
                    )
                res = self._deserialize_version_row(dup)
                res['idempotent_replay'] = True
                return res

            # 2. 约束与来源隔离校验
            manifest = self._validate_commit_constraints(
                org_id=org_id,
                course_id=course_id,
                student_id=student_id,
                method_kind=method_kind,
                provenance=provenance,
                evidence_ids=ev_ids,
                states=states,
                research_fields=research_fields_obj,
            )

            # 3. 查询最新节点执行 CAS 校验
            latest = self.conn.execute(
                """SELECT version_id, version, status, is_current FROM profile_versions
                   WHERE org_id=? AND course_id=? AND student_id=?
                   ORDER BY version DESC LIMIT 1""",
                (org_id, course_id, student_id),
            ).fetchone()
            latest_ver = latest['version'] if latest is not None else 0
            if expected_version is not None and latest_ver != expected_version:
                raise VersionConflictError(
                    f'CAS 版本冲突: 预期基线版本 {expected_version}，数据库当前最新为 {latest_ver}'
                )

            next_version = latest_ver + 1
            prev_id = latest['version_id'] if latest is not None else None
            version_id = f'pv_{uuid.uuid4().hex}'
            now = _utc_now()

            # 4. 若已有当前有效指针，先降级为 superseded 并保留 invalidated 状态不变
            self.conn.execute(
                """UPDATE profile_versions
                   SET is_current = 0,
                       status = CASE WHEN status = 'active' THEN 'superseded' ELSE status END
                   WHERE org_id=? AND course_id=? AND student_id=? AND is_current=1""",
                (org_id, course_id, student_id),
            )

            enriched_snapshot = deepcopy(profile_snapshot)
            enriched_snapshot['version_id'] = version_id
            enriched_snapshot['version'] = next_version
            enriched_snapshot['previous_version_id'] = prev_id
            enriched_snapshot['course_id'] = course_id
            enriched_snapshot['student_id'] = student_id
            enriched_snapshot['is_active'] = True
            enriched_snapshot['status'] = 'completed'
            profile_sha256 = fingerprint(enriched_snapshot)

            self.conn.execute(
                """INSERT INTO profile_versions(
                    version_id, org_id, course_id, student_id, version, previous_version_id,
                    trigger_type, trigger_event_key, trigger_grade_id, method_kind,
                    capability_status, method_version, provenance, status, is_current,
                    evidence_manifest_json, states_json, research_fields_json,
                    profile_snapshot_json, input_hash, profile_sha256, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    version_id,
                    org_id,
                    course_id,
                    student_id,
                    next_version,
                    prev_id,
                    trigger_type,
                    trigger_event_key,
                    trigger_grade_id,
                    method_kind,
                    capability_status,
                    method_version,
                    provenance,
                    'active',
                    1,
                    _canonical_json(manifest),
                    _canonical_json(states),
                    _canonical_json(research_fields_obj),
                    _canonical_json(enriched_snapshot),
                    input_hash,
                    profile_sha256,
                    now,
                ),
            )
            inserted = self.conn.execute('SELECT * FROM profile_versions WHERE version_id=?', (version_id,)).fetchone()
            res = self._deserialize_version_row(inserted)
            res['idempotent_replay'] = False
            return res

        return self._run_tx(_tx)

    def invalidate_current_version(
        self,
        *,
        org_id: str,
        course_id: str,
        student_id: str,
        reason: str,
        operator_id: str,
        trigger_event_key: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """显式将当前有效画像版本标为 invalidated 并落库审计，释放当前有效指针。"""
        def _tx():
            cur = self.conn.execute(
                """SELECT * FROM profile_versions
                   WHERE org_id=? AND course_id=? AND student_id=? AND is_current=1""",
                (org_id, course_id, student_id),
            ).fetchone()
            if cur is None:
                return None
            now = _utc_now()
            inv_id = f'pinv_{uuid.uuid4().hex}'
            self.conn.execute(
                """UPDATE profile_versions SET status='invalidated', is_current=0 WHERE version_id=?""",
                (cur['version_id'],),
            )
            self.conn.execute(
                """INSERT INTO profile_invalidations(
                    invalidation_id, version_id, org_id, course_id, student_id,
                    trigger_event_key, operator_id, reason, invalidated_at
                ) VALUES (?,?,?,?,?,?,?,?,?)""",
                (inv_id, cur['version_id'], org_id, course_id, student_id, trigger_event_key, operator_id, reason, now),
            )
            updated = self.conn.execute('SELECT * FROM profile_versions WHERE version_id=?', (cur['version_id'],)).fetchone()
            res = self._deserialize_version_row(updated)
            res['invalidation'] = {
                'invalidation_id': inv_id,
                'reason': reason,
                'operator_id': operator_id,
                'invalidated_at': now,
            }
            return res

        return self._run_tx(_tx)

    def get_current_profile(self, org_id: str, course_id: str, student_id: str) -> Optional[dict[str, Any]]:
        """读取当前唯一处于有效激活状态（is_current=1 且 active）的画像版本。"""
        with self._lock:
            row = self.conn.execute(
                """SELECT * FROM profile_versions
                   WHERE org_id=? AND course_id=? AND student_id=? AND is_current=1 AND status='active'""",
                (org_id, course_id, student_id),
            ).fetchone()
            return self._deserialize_version_row(row)

    def get_latest_version(self, org_id: str, course_id: str, student_id: str) -> Optional[dict[str, Any]]:
        """读取版本号最新的画像节点（包含已失效等待重建的节点）。"""
        with self._lock:
            row = self.conn.execute(
                """SELECT * FROM profile_versions
                   WHERE org_id=? AND course_id=? AND student_id=?
                   ORDER BY version DESC LIMIT 1""",
                (org_id, course_id, student_id),
            ).fetchone()
            return self._deserialize_version_row(row)

    def list_versions(self, org_id: str, course_id: str, student_id: str) -> list[dict[str, Any]]:
        """按版本升序返回学生在该课程下的完整不可变画像谱系。"""
        with self._lock:
            rows = self.conn.execute(
                """SELECT * FROM profile_versions
                   WHERE org_id=? AND course_id=? AND student_id=?
                   ORDER BY version ASC""",
                (org_id, course_id, student_id),
            ).fetchall()
            invs = {
                r['version_id']: dict(r)
                for r in self.conn.execute(
                    """SELECT * FROM profile_invalidations WHERE org_id=? AND course_id=? AND student_id=?""",
                    (org_id, course_id, student_id),
                ).fetchall()
            }
            items = []
            for row in rows:
                item = self._deserialize_version_row(row)
                if item['version_id'] in invs:
                    item['invalidation'] = invs[item['version_id']]
                items.append(item)
            return items

    def get_active_evidences(
        self,
        org_id: str,
        course_id: str,
        student_id: str,
        *,
        provenance_filter: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """仅查询当前处于 active 状态的证据集合，剔除所有 revoked / superseded 记录。"""
        with self._lock:
            sql = """SELECT evidence_id, source_type, provenance, judgment_source, evidence_kind,
                            packet_json, observed_at, knowledge_point_ids_json
                     FROM evidence_events
                     WHERE org_id=? AND course_id=? AND student_id=? AND lifecycle_status='active'"""
            params: list[Any] = [org_id, course_id, student_id]
            if provenance_filter is not None:
                sql += ' AND provenance=?'
                params.append(provenance_filter)
            sql += ' ORDER BY observed_at ASC, created_at ASC'
            rows = self.conn.execute(sql, tuple(params)).fetchall()
            results = []
            for r in rows:
                pkt = json.loads(r['packet_json'])
                pkt['evidence_id'] = r['evidence_id']
                pkt['data_provenance'] = r['provenance']
                pkt['source_type'] = r['source_type']
                pkt['judgment_source'] = r['judgment_source']
                pkt['knowledge_point_ids'] = json.loads(r['knowledge_point_ids_json'])
                results.append(pkt)
            return results
