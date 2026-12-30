"""Request-local batches for the workbench's existing task views."""

from collections import defaultdict

BATCH_SIZE = 200


class WorkbenchRows:
    """Load only the tasks selected by the caller's organization/role query.

    This object lives for one dashboard read. It deliberately retains no cache
    between requests, so changed assignments, permissions and progress are fresh.
    """

    def __init__(self, store, tasks, *, purchases=False):
        self.reports = defaultdict(list)
        self.approvals = defaultdict(list)
        self.pending = {}
        self.runs = {}
        self.progress = {}
        self.events = defaultdict(list)
        self.orders = {}
        for start in range(0,len(tasks),BATCH_SIZE):
            batch=tasks[start:start+BATCH_SIZE]
            ids=[task["id"] for task in batch]
            marks=",".join("?" for _ in ids)
            reports=store.many(f"""SELECT p.*,r.assignee,r.id AS review_id,r.data AS review_data,r.state AS review_state
                FROM reports p JOIN reviews r ON p.task=r.task AND p.version=r.version
                WHERE p.task IN ({marks}) ORDER BY p.task,p.version""",*ids)
            for row in reports:
                self.reports[row["task"]].append(row)
                if row["review_state"]=="pending":
                    self.pending[row["task"]]={"version":row["version"]}
            steps=store.many(f"""SELECT s.*,a.name FROM approval_steps s LEFT JOIN accounts a ON s.assignee=a.id
                WHERE s.task IN ({marks}) ORDER BY s.task,s.version,CASE s.stage WHEN 'leader' THEN 0 ELSE 1 END""",*ids)
            for row in steps:
                self.approvals[row["task"]].append(row)
            run_ids=list(dict.fromkeys(task["run"] for task in batch if task["run"]))
            if run_ids:
                run_marks=",".join("?" for _ in run_ids)
                self.runs.update((row["id"],row) for row in store.many(f"SELECT * FROM runs WHERE id IN ({run_marks})",*run_ids))
            approved=[task["id"] for task in batch if task["state"] in ("approved","canceled","deleted") and
                      any(report["state"]=="approved" for report in self.reports[task["id"]])] if purchases else []
            if not approved:
                continue
            approved_marks=",".join("?" for _ in approved)
            for row in store.many(f"SELECT * FROM procurement_progress WHERE task IN ({approved_marks})",*approved):
                self.progress[row["task"]]=row
            events=store.many(f"""SELECT e.task,e.seq,e.kind,e.at,e.subject,e.data,a.name FROM procurement_events e
                JOIN accounts a ON a.id=e.actor WHERE e.task IN ({approved_marks}) ORDER BY e.seq""",*approved)
            for row in events:
                self.events[row["task"]].append(row)
            orders=store.many(f"""SELECT o.*,a.name,a.active,a.role FROM procurement_orders o
                LEFT JOIN accounts a ON a.id=o.assignee WHERE o.task IN ({approved_marks})""",*approved)
            self.orders.update((row["task"],row) for row in orders)

    def steps(self, task, version):
        return [row for row in self.approvals[task] if row["version"]==version]

    def purchase(self, task):
        return self.progress.get(task),self.events[task],self.orders.get(task)
