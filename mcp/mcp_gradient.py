"""WorkBuddy adapter for planning and reviewed analysis. Never opens a serial port."""
from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
import uuid
from pathlib import Path

from fastmcp import FastMCP
from gradient import make_plan, validate_plan, assess, save_new, observation_template
from controller import run

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / 'workbuddy_runs'
VISION_PYTHON = Path(os.environ.get('FE_EDTA_VISION_PYTHON', sys.executable))
MODEL = Path(os.environ.get('FE_EDTA_MODEL', str(ROOT / 'models/baseline/fe_resnet18_v2.pth')))
NOTICE = '体积为计算值，不是实测值；本连接器不发送设备指令。演示参数不能直接用于实体实验。'


def example_config():
    return json.loads((ROOT / 'config.ten_tubes.json').read_text(encoding='utf-8-sig'))


def read_plan(plan_path: str):
    path = Path(plan_path).resolve()
    if not path.is_relative_to(RUNS.resolve()):
        raise ValueError('请选择 gradient_create_plan 返回的本连接器计划文件。')
    plan = json.loads(path.read_text(encoding='utf-8-sig'))
    validate_plan(plan)
    return plan


def summary(plan, path):
    return dict(plan_id=plan['plan_id'], plan_path=str(path), example_only=plan['example_only'],
                notice=NOTICE, rows=[dict(slot=r['slot'],
                sample_ml=r['transfers']['sample']['predicted_ml'],
                edta_ml=r['transfers']['edta']['predicted_ml'],
                diluent_ml=r['transfers'].get('diluent', {}).get('predicted_ml', 0),
                total_ml=r['predicted_total_ml']) for r in plan['rows']])


def gradient_get_setup() -> dict:
    """查看梯度滴定接口、演示配置及待标定项目。仅检查本地文件，不连接串口或摄像头。"""
    return dict(status='ready', capabilities=['梯度配液计算', '无设备演练', '单张图片模型分析', '人工复核后细化'],
                hardware_execution=False, live_camera_integrated=False,
                model_exists=MODEL.is_file(), vision_python_exists=VISION_PYTHON.is_file(),
                example_config=example_config(), example_doses_ml=example_config()['edta_doses_ml'],
                required_before_experiment=['确认铁试液预混组成及酸度', '试剂位置与反应管编号',
                    '工作容量和出液称量标定'],
                notice=NOTICE)


def gradient_create_plan(doses_ml: list[float] | None = None, config: dict | None = None) -> dict:
    """生成配液计划。默认10管、单列取液、等量待测液和梯度EDTA，无稀释液或成像步骤。"""
    cfg = copy.deepcopy(config) if config is not None else example_config()
    plan = make_plan(cfg, doses_ml if doses_ml is not None else cfg['edta_doses_ml'])
    path = RUNS / uuid.uuid4().hex / 'plan.json'
    save_new(path, plan)
    result = summary(plan, path)
    if cfg.get('create_review_template', True):
        observation_template(plan, path.with_suffix('.review.csv'))
        result['review_template'] = str(path.with_suffix('.review.csv'))
    result['device_mapping_complete'] = plan.get('device_mapping_complete', True)
    result['vendor_move_list'] = plan['vendor_move_list']
    result['verified_flags'] = {key: cfg.get(key, False) for key in
                               ['layout_verified', 'calibration_verified', 'chemistry_verified']}
    return result


def gradient_mock_plan(plan_path: str) -> dict:
    """无设备演练已生成计划。只写演练日志，固定mock模式，不打开串口、不驱动设备。"""
    plan = read_plan(plan_path)
    out = Path(plan_path).resolve().parent / ('mock-' + uuid.uuid4().hex)
    result = run(plan, 'mock', out)
    result.update(notice='纯软件演练完成，不代表实体设备或实际体积通过验证。', log_directory=str(out))
    return result


def gradient_assess_reviews(plan_path: str, observations: list[dict]) -> dict:
    """按人工复核划定变色区间。每条需plan_id、slot、reviewed_label(before/after/uncertain)、reviewer；不得编造复核。"""
    plan = read_plan(plan_path)
    result = assess(plan, observations)
    path = Path(plan_path).resolve().parent / ('review-' + uuid.uuid4().hex + '.json')
    save_new(path, dict(observations=observations, assessment=result))
    result['assessment_path'] = str(path)
    if result['status'] == 'refine':
        result['next_plan'] = gradient_create_plan(result['next_doses_ml'], plan['config'])
    result['interpretation_zh'] = '这是人工复核后的视觉变色区间，不是统计置信区间，也不等于已验证的化学计量终点。'
    return result


async def gradient_classify_images(plan_path: str, images: list[dict]) -> dict:
    """用既有ResNet18分析已裁剪的各管图片。images为[{slot:1,path:'绝对图片路径'}]；单帧不构成10秒终点确认，人工复核留空。"""
    plan = read_plan(plan_path)
    slots = {row['slot'] for row in plan['rows']}
    if not images or len(images) > len(slots):
        raise ValueError('图片数量必须在1至计划反应管数之间。')
    seen = set()
    for item in images:
        slot = item['slot']
        if isinstance(slot, bool) or not isinstance(slot, int) or slot not in slots or slot in seen:
            raise ValueError('图片管号缺失、重复或不属于当前计划。')
        seen.add(slot)
        p = Path(item['path'])
        if not p.is_absolute() or not p.is_file() or p.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff'}:
            raise ValueError('图片必须是已存在的本地图片绝对路径，且已经裁剪到对应液体区域。')
    if not VISION_PYTHON.is_file() or not MODEL.is_file():
        raise ValueError('未找到既有视觉Python环境或ResNet18权重。')
    request_path = Path(plan_path).resolve().parent / ('images-' + uuid.uuid4().hex + '.json')
    save_new(request_path, dict(plan_id=plan['plan_id'], images=images, model=str(MODEL)))
    proc = await asyncio.create_subprocess_exec(str(VISION_PYTHON), str(ROOT / 'workbuddy_image_worker.py'),
                str(request_path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                **({'creationflags': 0x08000000} if sys.platform == 'win32' else {}))
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            proc.kill()
        await proc.communicate()
        raise
    if proc.returncode:
        raise RuntimeError('图片模型分析失败: ' + stderr.decode('utf-8', errors='replace')[-1500:])
    result = json.loads(stdout.decode('utf-8'))
    save_new(request_path.with_suffix('.result.json'), result)
    return result


mcp = FastMCP('Fe-EDTA Gradient Assistant', instructions=
    'Fe-EDTA等铁试液/不同EDTA体积的人工辅助梯度滴定。先调用gradient_get_setup。'
    '本连接器仅计算、软件演练及图片分析，不提供实体加液接口。演示计划不得转交execute_moves执行。'
    '不得自动填写人工复核标签或把模型概率当作终点准确率。')
for func in [gradient_get_setup, gradient_create_plan, gradient_mock_plan,
             gradient_assess_reviews, gradient_classify_images]:
    mcp.tool(func)

if __name__ == '__main__':
    mcp.run()
