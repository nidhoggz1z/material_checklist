"""Lease-based CP delivery. Network I/O never holds a database transaction."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Lease:
    id: int
    send_no: int
    payload_ref: str
    until: int
    preset: str = "default"


def _current(conn,row):
    if row["rejection_id"] is not None:
        return True
    return conn.execute("""SELECT 1 FROM latest JOIN submissions USING(generation_id)
                           WHERE generation_id=? AND state IN ('DONE','FAILED')""",
                        (row["generation_id"],)).fetchone() is not None


class Outbox:
    def __init__(self,db,clock,settings):
        self.db, self.clock, self.settings = db, clock, settings

    def _policy(self, conn, row):
        policy = conn.execute("""SELECT callback_timeout,callback_attempts,preset FROM callback_policy
                                 WHERE request_id=?""", (row["generation_id"] or row["rejection_id"],)).fetchone()
        return policy or (self.settings.callback_timeout_seconds, self.settings.callback_attempts, "default")

    def _close(self,conn,row,number,now,code=None,error=None):
        delivery = conn.execute("SELECT request_id FROM deliveries WHERE outbox_id=? AND send_no=?",
                                (row["id"],number)).fetchone()
        if error in ("PAYLOAD_INVALID","NOT_SENT"):
            status = "NOT_SENT"
        elif code is None:
            status = "UNKNOWN"
            error = error or "DELIVERY_UNKNOWN"
        else:
            status = "SENT" if 200 <= code < 300 else "FAILED"
        due = now
        if not _current(conn,row):
            state = "SUPPRESSED"
            if error == "NOT_SENT":
                status = "SUPPRESSED"
        elif status == "NOT_SENT":
            state = "EXHAUSTED"
        elif status == "SENT":
            state = "SENT"
        elif delivery["request_id"] or row["attempts"] >= self._policy(conn, row)[1]:
            state = "EXHAUSTED"
        else:
            due += 1000*self.settings.callback_delays_seconds[row["attempts"]-1]
            state = "RETRY_WAIT" if due < row["send_deadline"] else "EXHAUSTED"
        conn.execute("""UPDATE deliveries SET status=?,http_code=?,error=?,finished_at=?
                        WHERE outbox_id=? AND send_no=?""",(status,code,error,now,row["id"],number))
        conn.execute("UPDATE outbox SET state=?,lease_until=NULL,next_at=? WHERE id=?",
                     (state,due,row["id"]))

    def _expire(self,conn,now):
        expired = conn.execute("""SELECT o.*,d.send_no FROM outbox o JOIN deliveries d ON d.outbox_id=o.id
            WHERE o.state='SENDING' AND o.lease_until<=? AND d.status IN ('SENDING','IN_FLIGHT')""",(now,)).fetchall()
        for row in expired:
            self._close(conn,row,row["send_no"],now)
        conn.execute("""UPDATE outbox SET state='EXHAUSTED' WHERE state IN ('READY','RETRY_WAIT')
                        AND (send_deadline<=? OR attempts>=coalesce(
                            (SELECT callback_attempts FROM callback_policy
                             WHERE request_id=coalesce(outbox.generation_id,outbox.rejection_id)),?))""",
                     (now, self.settings.callback_attempts))

    def claim(self):
        with self.db.write() as conn:
            now = self.clock.utc_ms()
            self._expire(conn,now)
            manual = conn.execute("""SELECT o.*,d.send_no FROM outbox o
                JOIN deliveries d ON d.outbox_id=o.id WHERE o.state='MANUAL_READY' AND d.status='QUEUED'
                ORDER BY o.next_at,o.id""").fetchall()
            for row in manual:
                if not _current(conn,row):
                    conn.execute("UPDATE outbox SET state='SUPPRESSED' WHERE id=?", (row["id"],))
                    conn.execute("""UPDATE deliveries SET status='SUPPRESSED',finished_at=?
                                    WHERE outbox_id=? AND send_no=?""", (now,row["id"],row["send_no"]))
                    continue
                timeout, _, preset = self._policy(conn, row)
                until = now + 1000*timeout
                conn.execute("UPDATE outbox SET state='SENDING',lease_until=? WHERE id=?", (until,row["id"]))
                conn.execute("""UPDATE deliveries SET status='SENDING',started_at=?
                                WHERE outbox_id=? AND send_no=?""", (now,row["id"],row["send_no"]))
                return Lease(row["id"],row["send_no"],row["payload_ref"],until,preset)
            for row in conn.execute("""SELECT * FROM outbox WHERE state IN ('READY','RETRY_WAIT')
                                       AND next_at<=? ORDER BY next_at,id""",(now,)).fetchall():
                if _current(conn,row):
                    return self._lease(conn,row,now)
                conn.execute("UPDATE outbox SET state='SUPPRESSED' WHERE id=?",(row["id"],))

    def _lease(self,conn,row,now,request=None):
        number = conn.execute("SELECT coalesce(max(send_no),0)+1 FROM deliveries WHERE outbox_id=?",
                              (row["id"],)).fetchone()[0]
        timeout, _, preset = self._policy(conn, row)
        until = now + 1000*timeout
        if request is None:
            until = min(until,row["send_deadline"])
        conn.execute("UPDATE outbox SET state='SENDING',lease_until=?,attempts=attempts+? WHERE id=?",
                     (until,int(request is None),row["id"]))
        conn.execute("""INSERT INTO deliveries(outbox_id,send_no,request_id,status,started_at)
                        VALUES (?,?,?,'SENDING',?)""",(row["id"],number,request,now))
        return Lease(row["id"],number,row["payload_ref"],until,preset)

    def enqueue_manual(self, generation, request, principal, reason):
        """Durably queue one manual send and return its stable attempt number."""
        with self.db.write() as conn:
            now = self.clock.utc_ms()
            self._expire(conn, now)
            prior = conn.execute("""SELECT o.generation_id,d.send_no FROM deliveries d
                                    JOIN outbox o ON o.id=d.outbox_id WHERE d.request_id=?""",
                                 (request,)).fetchone()
            if prior:
                return prior["send_no"] if prior["generation_id"] == generation else None
            row = conn.execute("SELECT * FROM outbox WHERE generation_id=?", (generation,)).fetchone()
            if row is None or row["state"] not in ("EXHAUSTED","READY","RETRY_WAIT") or not _current(conn,row):
                return None
            number = conn.execute("SELECT coalesce(max(send_no),0)+1 FROM deliveries WHERE outbox_id=?",
                                  (row["id"],)).fetchone()[0]
            conn.execute("""INSERT INTO deliveries(outbox_id,send_no,request_id,status,started_at)
                            VALUES (?,?,?,'QUEUED',?)""", (row["id"], number, request, now))
            conn.execute("UPDATE outbox SET state='MANUAL_READY',next_at=?,lease_until=NULL WHERE id=?",
                         (now, row["id"]))
            conn.execute("""INSERT INTO audit(outbox_id,generation_id,principal,action,reason,created_at)
                            VALUES (?,?,?,'REDELIVER',?,?)""", (row["id"],generation,principal,reason,now))
            return number

    def manual(self,generation,request,principal,reason):
        with self.db.write() as conn:
            now = self.clock.utc_ms()
            self._expire(conn,now)
            row = conn.execute("SELECT * FROM outbox WHERE generation_id=?",(generation,)).fetchone()
            if not row or row["state"] not in ("EXHAUSTED","READY","RETRY_WAIT") or not _current(conn,row):
                return None
            if conn.execute("SELECT 1 FROM deliveries WHERE request_id=?",(request,)).fetchone():
                return None
            conn.execute("""INSERT INTO audit(outbox_id,generation_id,principal,action,reason,created_at)
                            VALUES (?,?,?,'REDELIVER',?,?)""",(row["id"],generation,principal,reason,now))
            return self._lease(conn,row,now,request)

    def _owned(self,conn,lease):
        return conn.execute("""SELECT o.* FROM outbox o JOIN deliveries d ON d.outbox_id=o.id
            WHERE o.id=? AND o.state='SENDING' AND o.lease_until=? AND d.send_no=? AND d.status IN ('SENDING','IN_FLIGHT')""",
                            (lease.id,lease.until,lease.send_no)).fetchone()

    def begin_send(self,lease):
        with self.db.write() as conn:
            row = self._owned(conn,lease)
            now = self.clock.utc_ms()
            if row is None:
                return 0
            if not _current(conn,row):
                self._close(conn,row,lease.send_no,now,error="NOT_SENT")
                return 0
            if now >= lease.until:
                return 0
            changed = conn.execute("""UPDATE deliveries SET status='IN_FLIGHT'
                                      WHERE outbox_id=? AND send_no=? AND status='SENDING'""",
                                   (lease.id,lease.send_no)).rowcount
            return (lease.until-now)/1000 if changed else 0

    def finish(self,lease,code,error=None):
        with self.db.write() as conn:
            row = self._owned(conn,lease)
            if row is None:
                return False
            now = self.clock.utc_ms()
            if now >= lease.until:
                self._close(conn,row,lease.send_no,now)
                return False
            self._close(conn,row,lease.send_no,now,code,error)
            return True
