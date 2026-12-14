from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import quart
from contextlib import nullcontext

from langbot.pkg.api.http.controller.groups.platform.bots import BotsRouterGroup


pytestmark = pytest.mark.asyncio

SECRET_CONFIG = {'token': 'tenant-secret', 'app_secret': 'also-secret'}


async def create_client(*, role: str):
    quart_app = quart.Quart(__name__)
    account = SimpleNamespace(uuid='account-test', user='test@example.com')
    user_service = SimpleNamespace(
        get_authenticated_account=AsyncMock(return_value=account),
    )
    access = SimpleNamespace(
        execution=SimpleNamespace(
            instance_uuid='instance-test',
            placement_generation=1,
        ),
        workspace=SimpleNamespace(uuid='workspace-test'),
        membership=SimpleNamespace(
            uuid='membership-test',
            role=role,
            projection_revision=1,
        ),
    )

    async def get_bots(_context, *, include_secret=False):
        bot = {'uuid': 'bot-test', 'name': 'Test Bot'}
        if include_secret:
            bot['adapter_config'] = SECRET_CONFIG
        return [bot]

    async def get_runtime_bot_info(_context, _bot_uuid, *, include_secret=False):
        bot = {'uuid': 'bot-test', 'name': 'Test Bot'}
        if include_secret:
            bot['adapter_config'] = SECRET_CONFIG
        return bot

    bot_service = SimpleNamespace(
        get_bots=AsyncMock(side_effect=get_bots),
        get_runtime_bot_info=AsyncMock(side_effect=get_runtime_bot_info),
        update_bot=AsyncMock(),
    )
    application = SimpleNamespace(
        user_service=user_service,
        apikey_service=SimpleNamespace(
            authenticate_api_key=AsyncMock(
                return_value=SimpleNamespace(
                    instance_uuid='instance-test',
                    placement_generation=1,
                    api_key_uuid='api-key-test',
                    workspace_uuid='workspace-test',
                    permissions=frozenset({'resource.view'}),
                )
            )
        ),
        workspace_collaboration_service=SimpleNamespace(resolve_account_workspace=AsyncMock(return_value=access)),
        bot_service=bot_service,
    )
    router = BotsRouterGroup(application, quart_app)
    await router.initialize()
    return quart_app.test_client(), bot_service


async def test_registrations_for_runtime_without_query_action():
    from langbot.pkg.api.http.service.bot import BotService
    from langbot.pkg.plugin.connector import PluginRuntimeConnector
    from langbot.pkg.plugin.handler import RuntimeConnectionHandler
    from langbot_plugin.entities.io.errors import ActionCallError

    handler = object.__new__(RuntimeConnectionHandler)
    handler.installation_scope = lambda binding: nullcontext()

    async def unknown_action(action, payload, timeout):
        raise ActionCallError(f'Action {action.value} not found')

    handler.call_action = AsyncMock(side_effect=unknown_action)
    connector = SimpleNamespace(
        is_enable_plugin=True,
        _runtime_available=lambda: True,
        _runtime_handler=lambda: handler,
        _operation_bindings=AsyncMock(return_value=['installation']),
        require_workspace_context=AsyncMock(),
    )
    connector.list_plugin_registrations = PluginRuntimeConnector.list_plugin_registrations.__get__(connector)
    service = BotService(SimpleNamespace(plugin_connector=connector))
    service.get_bot = AsyncMock(return_value={})
    client, router_service = await create_client(role='viewer')
    router_service.get_plugin_registrations = service.get_plugin_registrations
    response = await client.get(
        '/api/v1/platform/bots/bot-test/plugin-registrations', headers={'Authorization': 'Bearer test-token'}
    )
    assert response.status_code == 200
    assert (await response.get_json())['data'] == {'plugins': None}
    handler.call_action.assert_awaited_once()


async def test_viewer_list_and_detail_never_receive_adapter_credentials():
    client, bot_service = await create_client(role='viewer')
    headers = {'Authorization': 'Bearer test-token'}

    list_response = await client.get('/api/v1/platform/bots', headers=headers)
    detail_response = await client.get('/api/v1/platform/bots/bot-test', headers=headers)

    assert list_response.status_code == 200
    assert detail_response.status_code == 200
    assert 'adapter_config' not in (await list_response.get_json())['data']['bots'][0]
    assert 'adapter_config' not in (await detail_response.get_json())['data']['bot']
    assert bot_service.get_bots.await_args.kwargs['include_secret'] is False
    assert bot_service.get_runtime_bot_info.await_args.kwargs['include_secret'] is False


async def test_resource_manager_can_read_adapter_credentials():
    client, bot_service = await create_client(role='developer')
    headers = {'Authorization': 'Bearer test-token'}

    list_response = await client.get('/api/v1/platform/bots', headers=headers)
    detail_response = await client.get('/api/v1/platform/bots/bot-test', headers=headers)

    assert (await list_response.get_json())['data']['bots'][0]['adapter_config'] == SECRET_CONFIG
    assert (await detail_response.get_json())['data']['bot']['adapter_config'] == SECRET_CONFIG
    assert bot_service.get_bots.await_args.kwargs['include_secret'] is True
    assert bot_service.get_runtime_bot_info.await_args.kwargs['include_secret'] is True


async def test_viewer_cannot_write_adapter_credentials():
    client, bot_service = await create_client(role='viewer')

    response = await client.put(
        '/api/v1/platform/bots/bot-test',
        headers={'Authorization': 'Bearer test-token'},
        json={'adapter_config': SECRET_CONFIG},
    )

    assert response.status_code == 403
    assert (await response.get_json())['code'] == 'permission_denied'
    bot_service.update_bot.assert_not_awaited()


@pytest.mark.parametrize('path', ['_/gwpad-token', 'bot-test/gwpad-login'])
async def test_gwpad_login_routes_require_resource_management(path):
    client, _ = await create_client(role='viewer')
    response = await client.post(
        '/api/v1/platform/bots/' + path, headers={'Authorization': 'Bearer test-token'}, json={'mode': 'mac'}
    )
    assert response.status_code == 403


async def test_gwpad_token_route_only_issues_for_operator_gateway(monkeypatch):
    from langbot.pkg.api.http.service import gwpad_login

    issue = AsyncMock(return_value='demo-account')
    monkeypatch.setattr(gwpad_login, 'issue_token', issue)
    client, _ = await create_client(role='developer')
    path = '/api/v1/platform/bots/_/gwpad-token'
    headers = {'Authorization': 'Bearer test-token'}
    body = {'mode': 'local', 'admin_token': 'demo-manager', 'api_url': 'https://untrusted.invalid'}
    denied = await client.post(path, headers=headers, json=body)
    assert denied.status_code == 400
    issue.assert_not_awaited()
    body['api_url'] = gwpad_login.LOCAL_API
    response = await client.post(path, headers=headers, json=body)
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    assert (await response.get_json())['data'] == {'access_token': 'demo-account'}
    issue.assert_awaited_once_with('local', 'demo-manager')


async def test_gwpad_login_router_polls_saved_account_and_switches_device(monkeypatch):
    from langbot.pkg.api.http.service import gwpad_login

    client, service = await create_client(role='developer')
    config = {'mode': 'cloud', 'access_token': 'demo-account'}
    bot = {'uuid': 'bot-test', 'adapter': 'gwpad', 'adapter_config': config}
    service.get_bot = AsyncMock(return_value=bot)
    offline = {'Success': False, 'CodeValue': 'SESSION_NOT_BOUND'}
    qr = {'Success': True, 'Data': {'QrBase64': 'data:image/png;base64,YWJj', 'Uuid': 'private-uuid'}}
    request = AsyncMock(
        side_effect=[
            offline,
            offline,
            qr,
            offline,
            qr,
            {
                'Success': True,
                'Data': {
                    'online': True,
                    'wxid': 'test',
                    'syncReady': True,
                    'loginDevice': 'Mac',
                },
            },
        ]
    )
    monkeypatch.setattr(gwpad_login.GWPadLogin, 'request', request)

    async def step(**payload):
        response = await client.post(
            '/api/v1/platform/bots/bot-test/gwpad-login', headers={'Authorization': 'Bearer test-token'}, json=payload
        )
        assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
        data = (await response.get_json())['data']
        assert 'private-uuid' not in str(data) and 'demo-account' not in str(data)
        return data

    assert await step(mode='ipad', status_only=True) == {'state': 'unbound'}
    first = await step(mode='ipad')
    second = await step(mode='mac', refresh=True, access_token='ignored')
    assert (first['qr_device'], second['qr_device']) == ('ipad', 'mac')
    assert first['session'] != second['session']
    assert await step(mode='ipad', session=first['session']) == {'state': 'expired'}
    assert await step(mode='mac', session=second['session']) == {'state': 'online', 'login_device': 'mac'}
    assert service.get_bot.await_args.kwargs['include_secret'] is True
    assert all(call.args[0] == ('cloud', 'demo-account') for call in request.await_args_list)
    assert [call.args[1] for call in request.await_args_list if 'QR' in call.args[1]] == ['GetQR', 'GetQRMac']
