#!/usr/bin/env python3
"""Project submission adapter used by the public CLI."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

import analysis_run as ar
import database_manager as db
import launcher_preflight as lp
import project_config as pc
import project_init as pi
import project_runtime as pr


def create(project, input_name, *, name=None, plan_only=False, no_reuse=False, alpine=pi.ALPINE):
    cfg = pc.load_project(project, 'analysis', alpine)
    ar.need(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*\.csv', input_name) is not None,
            'Supply a CSV filename in project/samplesheets, not an external path')
    sheet = cfg.samplesheets/input_name
    db.regular(sheet)
    ar.need(not (plan_only and no_reuse), '--no-reuse requires execution')
    env = pr.runtime_settings(cfg.settings,cfg.root,cfg.analysis_files['resources.json'])
    pr.validate_paths(cfg.settings,cfg.root,cfg.alpine,cfg.run_root/'analysis')
    ar.validate_paths(env,cfg.alpine,sheet,reads_root=str(cfg.raw_root),full_depth=True)
    plan = pr.inspect_site(cfg.settings,env,cfg.alpine,sheet)
    return ar.create(env,cfg.alpine,sheet,plan,name=name,reads_root=str(cfg.raw_root),
                     analysis_plan=plan_only,analysis=not plan_only,no_reuse=no_reuse,
                     project_config=cfg)


def main(alpine=pi.ALPINE):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',required=True)
    p.add_argument('--input',required=True)
    p.add_argument('--run-name')
    p.add_argument('--plan-only',action='store_true')
    p.add_argument('--no-reuse',action='store_true')
    a=p.parse_args()
    try:
        create(a.project,a.input,name=a.run_name,plan_only=a.plan_only,no_reuse=a.no_reuse,alpine=alpine)
    except db.BusyError as exc:
        print(f'BUSY: {exc}',file=sys.stderr); return 4
    except (lp.PreflightError,db.DatabaseError,OSError,ValueError,KeyError,TypeError,subprocess.CalledProcessError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr); return 2
    return 0


if __name__=='__main__':
    os.umask(0o077)
    sys.exit(main(alpine=Path(__file__).absolute().parents[1]))
