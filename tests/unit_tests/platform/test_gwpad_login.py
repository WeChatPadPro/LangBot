from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from langbot.pkg.api.http.service.gwpad_login import GWPadLogin

OFFLINE = {'Success': False, 'Code': -5, 'CodeValue': 'SESSION_NOT_BOUND'}
IMAGE = 'data:image/jpg;base64,YWJj'
BOT = {
    'adapter': 'gwpad',
    'uuid': 'bot',
    'adapter_config': {'mode': 'local', 'access_token': 'test-secret', 'api_url': 'http://127.0.0.1:18062/api'},
}
USER = SimpleNamespace(workspace_uuid='w', account_uuid='u')
QR = {'Code': 1, 'Success': True, 'Data': {'QrBase64': IMAGE, 'Uuid': 'example-id'}, 'DeviceId': 'example-device'}


@pytest.mark.parametrize('mode', ['mac', 'ipad'])
async def test_gwpad_qr_mode_and_confirmation(mode):
    flow = GWPadLogin()
    flow.request = AsyncMock(
        side_effect=[
            OFFLINE,
            QR,
            OFFLINE,
            {'Success': True, 'Data': {'status': 'scanned'}},
            OFFLINE,
            {'Success': True, 'Data': {'requires_face_verification': True, 'verification_qr_base64': IMAGE}},
            {'Success': True, 'Data': {'online': True, 'wxid': 'wxid_test'}},
        ]
    )
    view = await flow.run(USER, BOT, {'mode': mode})
    assert view['qr_device'] == mode
    assert view['image'] == IMAGE and 'example-id' not in str(view)
    assert flow.request.await_args.args[1] == ('GetQRMac' if mode == 'mac' else 'GetQR')
    query = {'mode': mode, 'session': view['session']}
    other = SimpleNamespace(workspace_uuid='w', account_uuid='other')
    assert (await flow.run(other, BOT, query))['state'] == 'expired'
    assert (await flow.run(USER, BOT, query))['state'] == 'scanned'
    check = flow.request.await_args.args
    if mode == 'mac':
        assert check[1:] == ('CheckMacQR', {'Uuid': 'example-id', 'deviceID': 'example-device'})
    else:
        assert check[1] == 'CheckQR?uuid=example-id'
    assert (await flow.run(USER, BOT, query))['state'] == 'face'
    assert (await flow.run(USER, BOT, query)) == {'state': 'online'}
    assert not flow.sessions


async def test_invalid_or_unowned_destination_is_never_contacted():
    flow = GWPadLogin()
    flow.request = AsyncMock()
    config = dict(BOT['adapter_config'], api_url='https://untrusted.invalid')
    assert (await flow.run(USER, dict(BOT, adapter_config=config), {'mode': 'ipad'}))['state'] == 'configuration'
    assert (await flow.run(USER, BOT, {'mode': 'phone'}))['state'] == 'invalid'
    flow.request.assert_not_called()


@pytest.mark.parametrize('mode', ['local', 'cloud'])
async def test_gwpad_token_creation_uses_only_management_headers(mode, monkeypatch):
    from unittest.mock import MagicMock
    from langbot.pkg.api.http.service import gwpad_login

    http = MagicMock()
    http.post.return_value.__aenter__.return_value.status = 200
    monkeypatch.setattr(gwpad_login.httpclient, 'get_session', lambda: http)
    payload = {'Success': True, 'Data': {'token': 'account'}} if mode == 'local' else {'cloud_access_token': 'account'}
    monkeypatch.setattr(gwpad_login.httpclient, 'read_json_limited', AsyncMock(return_value=payload))
    assert await gwpad_login.issue_token(mode, '') is None
    http.post.assert_not_called()
    assert await gwpad_login.issue_token(mode, 'test-admin') == 'account'
    call = http.post.call_args
    assert call.args[0] == (
        'http://127.0.0.1:18062/api/Admin/GenAuthKey'
        if mode == 'local'
        else 'https://api.gwpad.com/v1/Cloud/AccessTokens'
    )
    assert call.kwargs['headers'] == {('X-Admin-Token' if mode == 'local' else 'X-Admin-cloudToken'): 'test-admin'}
    assert call.kwargs['allow_redirects'] is False


async def test_cloud_qr_uses_cloud_credential_only():
    flow = GWPadLogin()
    config = dict(BOT['adapter_config'], mode='cloud', api_url='')
    flow.request = AsyncMock(side_effect=[OFFLINE, QR])
    assert (await flow.run(USER, dict(BOT, adapter_config=config), {'mode': 'mac'}))['state'] == 'waiting'
    assert flow.request.await_args.args[0] == ('cloud', 'test-secret')


async def test_unbound_account_http_conflict_can_start_login(monkeypatch):
    from unittest.mock import MagicMock
    from langbot.pkg.api.http.service import gwpad_login
    from langbot.pkg.platform.adapters.gwpad.client import GWPadClient, GWPadPending

    http = MagicMock()
    http.request.return_value.__aenter__.return_value.status = 409
    monkeypatch.setattr(gwpad_login.httpclient, 'get_session', lambda: http)
    monkeypatch.setattr(gwpad_login.httpclient, 'read_json_limited', AsyncMock(return_value=OFFLINE))
    assert await GWPadLogin().request(('local', 'test'), 'GetLoginStatus?autoLogin=false') == OFFLINE
    client = GWPadClient(dict(BOT['adapter_config'], websocket_url='ws://127.0.0.1:18089/ws/sync'))
    with pytest.raises(GWPadPending):
        await client.account()


ONLINE = {'Success': True, 'Data': {'wxid': 'test', 'online': True, 'syncReady': True}}
INIT = {
    'Success': False,
    'CodeValue': 'SESSION_INITIALIZING',
    'Data': {'loginState': 'initializing', 'sessionReady': True, 'loginAt': 42},
}


async def test_mac_slider_continues_until_online(monkeypatch):
    from unittest.mock import MagicMock
    from langbot.pkg.api.http.service import gwpad_login

    flow = GWPadLogin()
    http = MagicMock()
    http.request.return_value.__aenter__.return_value.status = 401
    monkeypatch.setattr(gwpad_login.httpclient, 'get_session', lambda: http)
    done = {
        'Success': False,
        'Code': -4,
        'CodeValue': 'CREDENTIAL_EXPIRED',
        'Message': '已过滑块，请点击确定，再次检测二维码',
    }
    monkeypatch.setattr(gwpad_login.httpclient, 'read_json_limited', AsyncMock(return_value=done))
    assert await flow.request(('local', 'test'), 'CheckMacQR', {}) == done
    slider = {
        'Code': -3,
        'Data': {
            'data': {
                'verification': {
                    'Status': 'awaiting_slider',
                    'VerificationURL': 'https://weixin110.qq.com/test',
                    'ticket': 'hidden',
                }
            }
        },
    }
    flow.request = AsyncMock(
        side_effect=[
            OFFLINE,
            QR,
            OFFLINE,
            slider,
            OFFLINE,
            done,
            OFFLINE,
            {'Success': True, 'Data': {'status': 'logged_in'}},
            OFFLINE,
            ONLINE,
        ]
    )
    query = {'mode': 'mac'}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    view = await flow.run(USER, BOT, query)
    assert view['state'] == 'slider' and view['url'] == 'https://weixin110.qq.com/test' and 'hidden' not in str(view)
    assert (await flow.run(USER, BOT, query))['state'] == 'slider_done'
    assert (await flow.run(USER, BOT, query))['state'] == 'confirming'
    assert (await flow.run(USER, BOT, query))['state'] == 'confirming'
    assert (await flow.run(USER, BOT, query)) == {'state': 'online'}
    assert sum(call.args[1] == 'CheckMacQR' for call in flow.request.await_args_list) == 3


async def test_status_only_never_creates_qr_or_replays_recovery():
    flow = GWPadLogin()
    flow.request = AsyncMock(side_effect=[OFFLINE, INIT, INIT, INIT, INIT, ONLINE])
    check = {'mode': 'mac', 'status_only': True}
    assert (await flow.run(USER, BOT, check))['state'] == 'unbound'
    assert (await flow.run(USER, BOT, check))['state'] == 'initializing'
    for _ in range(2):
        assert (await flow.run(USER, BOT, {'mode': 'mac'}))['state'] == 'initializing'
    assert (await flow.run(USER, BOT, {'mode': 'mac', 'session': 'old'}))['state'] == 'online'
    assert sum(call.args[1] == 'GetLoginStatus?autoLogin=true' for call in flow.request.await_args_list) == 1
    assert all(call.args[1].startswith('GetLoginStatus') for call in flow.request.await_args_list)


@pytest.mark.parametrize(
    'url',
    [
        '//evil.invalid',
        'https://weixin110.qq.com@evil.invalid/',
        'javascript:alert(1)',
        '/api/other',
        '/api/Login/PadFacePage?challenge_id=a&access_token=b',
    ],
)
def test_challenge_stays_on_verified_origins(url):
    from langbot.pkg.api.http.service.gwpad_login import challenge_url

    assert not challenge_url('local', url)
    assert (
        challenge_url('local', '/api/Login/PadFacePage?challenge_id=synthetic')
        == 'http://127.0.0.1:18062/api/Login/PadFacePage?challenge_id=synthetic'
    )


@pytest.mark.parametrize(
    ('http_status', 'reason', 'state'),
    [
        (400, 'ACCOUNT_OFFLINE', 'offline'),
        (409, 'SESSION_INITIALIZING', 'initializing'),
        (409, 'SESSION_NOT_BOUND', 'unbound'),
    ],
)
async def test_expected_status_is_not_transport_failure(monkeypatch, http_status, reason, state):
    from unittest.mock import MagicMock
    from langbot.pkg.api.http.service import gwpad_login
    from langbot.pkg.platform.adapters.gwpad.client import GWPadClient, GWPadPending

    http = MagicMock()
    http.request.return_value.__aenter__.return_value.status = http_status
    monkeypatch.setattr(gwpad_login.httpclient, 'get_session', lambda: http)
    monkeypatch.setattr(
        gwpad_login.httpclient, 'read_json_limited', AsyncMock(return_value={'CodeValue': reason, 'Success': False})
    )
    client = GWPadClient(dict(BOT['adapter_config'], websocket_url='ws://127.0.0.1:18089/ws/sync'))
    with pytest.raises(GWPadPending, match=state):
        await client.account()


async def test_token_rotation_replaces_qr_immediately_and_rejects_stale_tab():
    flow = GWPadLogin()
    flow.request = AsyncMock(
        side_effect=[
            OFFLINE,
            QR,
            OFFLINE,
            dict(QR, Data={**QR['Data'], 'Uuid': 'second'}),
            OFFLINE,
            {'Data': {'status': 'scanned'}},
        ]
    )
    mode = {'mode': 'mac'}
    first = await flow.run(USER, BOT, mode)
    changed = dict(BOT, adapter_config=dict(BOT['adapter_config'], access_token='new-test'))
    second = await flow.run(USER, changed, mode)
    assert first['session'] != second['session']
    assert await flow.run(USER, changed, dict(mode, session=first['session'])) == {'state': 'expired'}
    assert flow.request.await_count == 4
    assert (await flow.run(USER, changed, dict(mode, session=second['session'])))['state'] == 'scanned'
    assert flow.request.await_args.args[0] == ('local', 'new-test')
    assert flow.request.await_args.args[2]['Uuid'] == 'second'


@pytest.mark.parametrize('stage', ['status', 'issue', 'poll'])
@pytest.mark.parametrize(
    ('reason', 'state'),
    [
        ('CREDENTIAL_EXPIRED', 'credential'),
        ('ACCOUNT_NOT_FOUND', 'credential'),
        ('ACCOUNT_SAFETY_HOLD', 'protected'),
        ('ACCESS_TOKEN_ACCOUNT_CONFLICT', 'conflict'),
    ],
)
async def test_terminal_account_state_ends_login(stage, reason, state):
    flow = GWPadLogin()
    responses = {'status': [], 'issue': [OFFLINE], 'poll': [OFFLINE, QR, OFFLINE]}[stage]
    responses.append({'Success': False, 'Code': -4, 'CodeValue': reason, 'Message': '账号已过期'})
    flow.request = AsyncMock(side_effect=responses)
    query = {'mode': 'mac'}
    if stage == 'poll':
        query['session'] = (await flow.run(USER, BOT, query))['session']
    assert await flow.run(USER, BOT, query) == {'state': state}
    assert not flow.sessions
    assert flow.request.await_count == len(responses)


@pytest.mark.parametrize('template', ['login_verify_entrances', 'w_security_center_website'])
async def test_mac_official_challenge_links_and_resume(template):
    from langbot.pkg.api.http.service.gwpad_login import challenge_url

    url = f'https://shminorshort.weixin.qq.com/security/readtemplate?t={template}/w_tcaptcha'
    assert not challenge_url('local', url.replace('shminorshort.', 'unrelated.'))
    assert not challenge_url('local', url.replace('w_tcaptcha', 'other'))
    assert not challenge_url('local', url + '&access_token=hidden')
    flow = GWPadLogin()
    challenge = {
        'Code': -3,
        'CodeValue': 'CREDENTIAL_DISABLED',
        'Message': '需要完成设备验证',
        'Data': {'verification_url': url},
    }
    flow.request = AsyncMock(
        side_effect=[OFFLINE, QR, OFFLINE, challenge, OFFLINE, {'Data': {'status': 'resuming_login'}}]
    )
    query = {'mode': 'mac'}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    assert await flow.run(USER, BOT, query) == {
        'state': 'slider',
        'session': query['session'],
        'url': url,
        'qr_device': 'mac',
    }
    assert await flow.run(USER, BOT, query) == {'state': 'confirming', 'session': query['session'], 'qr_device': 'mac'}


async def test_status_only_and_stale_sessions_cannot_trigger_recovery():
    flow = GWPadLogin()
    flow.request = AsyncMock(side_effect=[OFFLINE, QR, INIT, INIT])
    query = {'mode': 'ipad'}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    assert await flow.run(USER, BOT, dict(query, status_only=True)) == {'state': 'initializing'}
    assert flow.sessions
    flow.sessions.clear()  # worker restart, the browser still has the old handle
    assert await flow.run(USER, BOT, query) == {'state': 'initializing'}
    assert not any(call.args[1].endswith('autoLogin=true') for call in flow.request.await_args_list)


async def test_refresh_timeout_cannot_resurrect_old_qr():
    flow = GWPadLogin()
    flow.request = AsyncMock(side_effect=[OFFLINE, QR, OFFLINE, TimeoutError(), OFFLINE])
    query = {'mode': 'mac'}
    first = await flow.run(USER, BOT, query)
    assert await flow.run(USER, BOT, dict(query, refresh=True)) == {'state': 'unavailable'}
    assert await flow.run(USER, BOT, dict(query, session=first['session'])) == {'state': 'expired'}
    assert not flow.sessions


async def test_passive_tab_cannot_steal_recovery_from_active_login():
    flow = GWPadLogin()
    flow.request = AsyncMock(side_effect=[OFFLINE, QR, INIT, INIT, ONLINE])
    query = {'mode': 'mac'}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    assert await flow.run(USER, BOT, {'mode': 'ipad', 'status_only': True}) == {'state': 'initializing'}
    assert (await flow.run(USER, BOT, query))['state'] == 'online'
    assert flow.request.await_args.args[1] == 'GetLoginStatus?autoLogin=true'
    assert not flow.sessions


def gateway_heartbeat(success=0, failure=150, failures=5, **fields):
    return {
        'Success': True,
        'Code': 0,
        'Data': {
            'online': True,
            'loginState': 'online',
            'sessionReady': True,
            'wxid': 'test',
            'loginAt': 100,
            'longLinkReady': True,
            'syncReady': False,
            'heartbeatStatus': {'consecutiveFailures': failures, 'lastFailureAt': failure, 'lastSuccessAt': success},
            **fields,
        },
    }


@pytest.mark.parametrize(
    ('result', 'expected'),
    [
        (gateway_heartbeat(), 'offline'),
        (gateway_heartbeat(failures=1), 'uncertain'),
        (gateway_heartbeat(success=125), 'uncertain'),
        (gateway_heartbeat(success=90), 'offline'),
        (gateway_heartbeat(failure=90), 'sync_pending'),
        (gateway_heartbeat(failures=0, failure=0), 'sync_pending'),
        (gateway_heartbeat(success=160, syncReady=True), 'online'),
        (gateway_heartbeat(sessionReady=False, syncReady=True), 'offline'),
        (gateway_heartbeat(loginState='offline', syncReady=True), 'offline'),
        (gateway_heartbeat(syncReady=True), 'uncertain'),
    ],
)
async def test_long_link_is_not_proof_of_login(result, expected):
    flow = GWPadLogin()
    flow.request = AsyncMock(return_value=result)
    assert await flow.run(USER, BOT, {'mode': 'mac', 'status_only': True}) == {'state': expected}
    expected_paths = ['GetLoginStatus?autoLogin=false']
    if expected == 'online':
        expected_paths.append('GetCacheInfo')
    assert [call.args[1] for call in flow.request.await_args_list] == expected_paths


async def test_stale_link_does_not_block_new_qr_or_resubmit_consumed_qr():
    flow = GWPadLogin()
    old = gateway_heartbeat()
    fresh = gateway_heartbeat(loginAt=200)
    flow.request = AsyncMock(side_effect=[old, QR, old, {'Data': {'status': 'scanned'}}, fresh, ONLINE])
    query = {'mode': 'mac'}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    assert (await flow.run(USER, BOT, query))['state'] == 'scanned'
    assert await flow.run(USER, BOT, query) == {'state': 'sync_pending', 'scan_device': 'mac'}
    assert not flow.sessions
    assert await flow.run(USER, BOT, {'mode': 'mac', 'status_only': True}) == {'state': 'online'}
    assert sum(call.args[1] == 'CheckMacQR' for call in flow.request.await_args_list) == 1


async def test_client_ignores_stale_long_link(monkeypatch):
    from unittest.mock import MagicMock
    from langbot.pkg.api.http.service import gwpad_login
    from langbot.pkg.platform.adapters.gwpad.client import GWPadClient, GWPadPending

    http = MagicMock()
    http.request.return_value.__aenter__.return_value.status = 200
    monkeypatch.setattr(gwpad_login.httpclient, 'get_session', lambda: http)
    monkeypatch.setattr(gwpad_login.httpclient, 'read_json_limited', AsyncMock(return_value=gateway_heartbeat()))
    client = GWPadClient(dict(BOT['adapter_config'], websocket_url='ws://127.0.0.1:18089/ws/sync'))
    with pytest.raises(GWPadPending, match='offline'):
        await client.account()


@pytest.mark.parametrize('mode', ['ipad', 'mac'])
async def test_repeated_processing_does_not_reset_confirmation_deadline(mode):
    flow = GWPadLogin()
    flow.request = AsyncMock(
        side_effect=[
            OFFLINE,
            QR,
            OFFLINE,
            {'Success': True, 'Message': '登录处理中'},
            OFFLINE,
            {'Success': True, 'Data': {'status': 'resuming_login'}},
            OFFLINE,
        ]
    )
    query = {'mode': mode}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    assert (await flow.run(USER, BOT, query))['state'] == 'confirming'
    session = next(iter(flow.sessions.values()))
    session['confirming_since'] -= 30
    assert (await flow.run(USER, BOT, query))['state'] == 'confirming'
    session['confirming_since'] -= 16
    assert await flow.run(USER, BOT, query) == {'state': 'confirmation_timeout'}
    assert not flow.sessions


@pytest.mark.parametrize(
    ('reason', 'expected'), [('PAD_QR_AUTH_FAILED', 'failed'), ('ACCESS_TOKEN_ACCOUNT_CONFLICT', 'conflict')]
)
async def test_pad_auth_failure_ends_pending_session(reason, expected):
    flow = GWPadLogin()
    flow.request = AsyncMock(side_effect=[OFFLINE, QR, OFFLINE, {'Success': False, 'CodeValue': reason}])
    query = {'mode': 'ipad'}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    assert await flow.run(USER, BOT, query) == {'state': expected}
    assert not flow.sessions


async def test_legacy_binding_failure_is_sanitized(monkeypatch):
    from unittest.mock import MagicMock
    from langbot.pkg.api.http.service import gwpad_login

    http = MagicMock()
    http.request.return_value.__aenter__.return_value.status = 500
    monkeypatch.setattr(gwpad_login.httpclient, 'get_session', lambda: http)
    monkeypatch.setattr(
        gwpad_login.httpclient,
        'read_json_limited',
        AsyncMock(
            side_effect=[
                {'Success': False, 'Message': 'save failed: authcode already bound to another wxid (sensitive)'},
                {'Success': False, 'Message': 'unknown'},
            ]
        ),
    )
    flow = GWPadLogin()
    assert await flow.request(('local', 'test'), 'CheckQR', {}) == {
        'Success': False,
        'CodeValue': 'ACCESS_TOKEN_ACCOUNT_CONFLICT',
    }
    with pytest.raises(ValueError):
        await flow.request(('local', 'test'), 'CheckQR', {})


@pytest.mark.parametrize('kind,expected', [('mac', 'mac'), ('ipad', 'ipad'), ('other', None)])
async def test_status_device_independent_of_selected_qr(kind, expected):
    flow = GWPadLogin()
    flow.request = AsyncMock(
        return_value=dict(ONLINE, Data=dict(ONLINE['Data'], loginDevice=kind, device_name='private'))
    )
    result = await flow.run(USER, BOT, {'mode': 'ipad', 'status_only': True})
    assert result == ({'state': 'online', 'login_device': expected} if expected else {'state': 'online'})


@pytest.mark.parametrize('kind,expected', [('UnifiedPCMac 15 arm64', 'mac'), ('iPad iPadOS27.0', 'ipad')])
async def test_old_gateway_device_receipt_scoped_to_token_and_login_generation(kind, expected):
    flow = GWPadLogin()
    ready = dict(ONLINE, Data=dict(ONLINE['Data'], loginAt=42))
    other = dict(ONLINE, Data=dict(ONLINE['Data'], loginAt=43))
    receipt = {'Success': True, 'Data': {'status': 'logged_in', 'device_type': kind, 'login_at': 42}}
    flow.request = AsyncMock(side_effect=[OFFLINE, QR, OFFLINE, receipt, ready, ready, other, ready])
    query = {'mode': expected}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    assert (await flow.run(USER, BOT, query))['state'] == 'confirming'
    assert await flow.run(USER, BOT, query) == {'state': 'online', 'login_device': expected}
    passive = {'mode': 'ipad', 'status_only': True}
    assert await flow.run(USER, BOT, passive) == {'state': 'online', 'login_device': expected}
    assert await flow.run(USER, BOT, passive) == {'state': 'online'}
    assert await flow.run(USER, BOT, passive) == {'state': 'online'}


async def test_token_change_does_not_leak_last_scan_device():
    flow = GWPadLogin()
    ready = dict(ONLINE, Data=dict(ONLINE['Data'], loginAt=42))
    flow.request = AsyncMock(
        side_effect=[OFFLINE, QR, OFFLINE, {'Success': True, 'Data': {'status': 'scanned'}}, ready, ready]
    )
    query = {'mode': 'mac'}
    query['session'] = (await flow.run(USER, BOT, query))['session']
    assert (await flow.run(USER, BOT, query))['state'] == 'scanned'
    assert await flow.run(USER, BOT, query) == {'state': 'online', 'scan_device': 'mac'}
    changed = dict(BOT, adapter_config=dict(BOT['adapter_config'], access_token='new-test'))
    assert await flow.run(USER, changed, {'mode': 'ipad', 'status_only': True}) == {'state': 'online'}


@pytest.mark.parametrize(
    'changes,expected',
    [
        ({}, 'mac'),
        ({'wxid': 'other'}, None),
        ({'login_at': 99}, None),
        ({'session_ready': False}, None),
        ({'device_type': 'iPad iPadOS27.0'}, 'ipad'),
        ({'device_type': 'unrecognized'}, None),
    ],
)
async def test_device_cache_requires_matching_online_session(changes, expected):
    flow = GWPadLogin()
    status = gateway_heartbeat(success=160, syncReady=True)
    info = {
        'session_ready': True,
        'wxid': 'test',
        'login_at': 100,
        'device_type': 'UnifiedPCMac 27 arm64',
        'device_name': 'private',
        **changes,
    }
    flow.request = AsyncMock(side_effect=[status, {'Success': True, 'Data': info}, status])
    query = {'status_only': True, 'mode': 'ipad'}
    for _ in range(2):
        result = await flow.run(USER, BOT, query)
        assert result == ({'state': 'online', 'login_device': expected} if expected else {'state': 'online'})
    assert flow.request.await_args_list[1].args == (('local', 'test-secret'), 'GetCacheInfo', {})
    assert flow.request.await_count == 3


async def test_optional_device_timeout_does_not_invalidate_login():
    flow = GWPadLogin()
    flow.request = AsyncMock(side_effect=[gateway_heartbeat(success=160, syncReady=True), TimeoutError()])
    assert await flow.run(USER, BOT, {'mode': 'ipad', 'status_only': True}) == {'state': 'online'}


@pytest.mark.parametrize('device', ['ipad', 'mac'])
async def test_local_gateway_lifecycle_over_http(device, monkeypatch):
    from aiohttp import ClientSession, web
    from aiohttp.test_utils import TestServer
    from langbot.pkg.api.http.service import gwpad_login

    app = web.Application()
    status = 'offline'
    checks = []

    async def create(request):
        assert request.headers.get('X-Admin-Token') == 'demo-manager'
        assert 'X-Access-Token' not in request.headers
        return web.json_response({'Success': True, 'Code': 0, 'Data': {'token': 'demo-account'}})

    async def login(request):
        action = request.match_info['action']
        assert request.headers.get('X-Access-Token') == 'demo-account'
        assert 'X-Admin-Token' not in request.headers
        if action == 'GetLoginStatus':
            assert request.method == 'GET' and request.query['autoLogin'] == 'false'
            if status == 'offline':
                return web.json_response(OFFLINE, status=409)
            return web.json_response(
                {
                    'Success': True,
                    'Data': {
                        'online': True,
                        'wxid': 'test',
                        'loginDevice': device,
                        'syncReady': status == 'ready',
                    },
                }
            )
        assert request.method == 'POST'
        if action == ('GetQRMac' if device == 'mac' else 'GetQR'):
            return web.json_response(QR)
        if device == 'mac':
            assert action == 'CheckMacQR' and (await request.json())['Uuid'] == QR['Data']['Uuid']
        else:
            assert action == 'CheckQR' and request.query['uuid'] == QR['Data']['Uuid']
        checks.append(action)
        return web.json_response({'Success': True, 'Data': {'status': 'logged_in'}})

    app.router.add_post('/api/Admin/GenAuthKey', create)
    app.router.add_route('*', '/api/Login/{action}', login)
    async with TestServer(app) as server, ClientSession() as session:
        monkeypatch.setattr(gwpad_login.httpclient, 'get_session', lambda: session)
        url = str(server.make_url('/api'))
        monkeypatch.setattr(gwpad_login, 'LOCAL_API', url)
        token = await gwpad_login.issue_token('local', 'demo-manager')
        assert token == 'demo-account'
        bot = dict(BOT, adapter_config={'mode': 'local', 'api_url': url, 'access_token': token})
        flow = GWPadLogin()
        start = await flow.run(USER, bot, {'mode': device})
        assert start['qr_device'] == device
        poll = {'mode': device, 'session': start['session']}
        assert (await flow.run(USER, bot, poll))['state'] == 'confirming'
        status = 'pending'
        assert (await flow.run(USER, bot, poll))['state'] == 'sync_pending'
        passive = {'mode': device, 'status_only': True}
        status = 'ready'
        assert await flow.run(USER, bot, passive) == {'state': 'online', 'login_device': device}
        status = 'offline'
        assert await flow.run(USER, bot, passive) == {'state': 'unbound'}
        assert len(checks) == 1 and not flow.sessions
