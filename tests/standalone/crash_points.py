from unittest.mock import patch
from checklist.pipeline import run
from checklist.results.projection import project
if __package__:
    from .callback_samples import materials
else:
    from callback_samples import materials


class PowerLoss(BaseException):
    pass


async def reboot_scenario(case):
    seen = []
    original = run.commit
    async def prepare(job):
        return None
    async def generate(job,_,day):
        seen.append(job.claim.round_number)
        return dict(projection=project(materials()[:int(job.claim.round_number==3)],day))

    def crash(job,report,now):
        retry = original(job,report,now)
        if job.claim.round_number==2:
            raise PowerLoss
        return retry

    with patch.object(run,"commit",crash), case.assertRaises(PowerLoss):
        await run.run(case.job,prepare,generate)
    case.assertEqual(case.rows("SELECT id FROM outbox"),[])
    case.queue.recover()
    job = case.claim()
    case.assertEqual(job.claim.deadline,case.job.claim.deadline)
    case.assertEqual(job.claim.round_number,3)
    with patch.object(run,"commit",side_effect=PowerLoss),case.assertRaises(PowerLoss):
        await run.run(job,prepare,generate)
    case.assertEqual(case.rows("SELECT id FROM outbox"),[])
    case.queue.recover()
    job = case.claim()
    def after(*args):
        original(*args)
        raise PowerLoss
    with patch.object(run,"commit",after),case.assertRaises(PowerLoss):
        await run.run(job,prepare,generate)
    case.assertEqual(seen,[1,2,3])
