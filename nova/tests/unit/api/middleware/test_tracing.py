# Copyright 2024 OpenStack Foundation
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

import importlib
import sys
from unittest import mock

from oslo_config import cfg
import webob

from nova.common import tracing
from nova import test

CONF = cfg.CONF

# Check whether opentelemetry is actually importable.
try:
    import opentelemetry  # noqa: F401
    _HAS_OTEL = True
except ImportError:
    _HAS_OTEL = False


def _create_otel_mocks():
    """Create mock modules for opentelemetry when it is not installed."""
    mocks = {}

    otel = mock.MagicMock()
    # Set up SpanKind enum-like attribute
    otel.trace.SpanKind.SERVER = 'SERVER'
    # Set up StatusCode enum-like attribute
    otel.trace.StatusCode.ERROR = 'ERROR'

    mocks['opentelemetry'] = otel
    mocks['opentelemetry.trace'] = otel.trace
    mocks['opentelemetry.trace.propagation'] = otel.trace.propagation
    mocks['opentelemetry.context'] = otel.context
    mocks['opentelemetry.propagate'] = otel.propagate
    mocks['opentelemetry.propagators'] = otel.propagators
    mocks['opentelemetry.propagators.composite'] = otel.propagators.composite
    mocks['opentelemetry.sdk'] = otel.sdk
    mocks['opentelemetry.sdk.resources'] = otel.sdk.resources
    mocks['opentelemetry.sdk.trace'] = otel.sdk.trace
    mocks['opentelemetry.sdk.trace.export'] = otel.sdk.trace.export
    mocks['opentelemetry.sdk.trace.sampling'] = otel.sdk.trace.sampling
    mocks['opentelemetry.baggage'] = otel.baggage
    mocks['opentelemetry.baggage.propagation'] = otel.baggage.propagation

    return mocks, otel


def _make_middleware(enabled=False):
    tracing.register_opts(CONF)
    CONF.set_override('enabled', enabled, group='tracing')
    from nova.api.middleware import tracing as tracing_mw
    importlib.reload(tracing_mw)
    app = webob.Response('OK')
    middleware = tracing_mw.TracingMiddleware(app)
    return middleware


class TestTracingMiddlewareDisabled(test.NoDBTestCase):
    def setUp(self):
        super(TestTracingMiddlewareDisabled, self).setUp()
        self.middleware = _make_middleware(enabled=False)

    def test_tracing_not_enabled(self):
        self.assertFalse(self.middleware._tracing_enabled)

    def test_process_request_noop(self):
        req = webob.Request.blank('/v2.1/servers')
        result = self.middleware.process_request(req)
        self.assertIsNone(result)
        self.assertNotIn('otel.span', req.environ)

    def test_process_response_noop(self):
        req = webob.Request.blank('/v2.1/servers')
        resp = webob.Response()
        resp.request = req
        result = self.middleware.process_response(resp)
        self.assertEqual(resp, result)


class TestTracingMiddlewareEnabled(test.NoDBTestCase):
    def setUp(self):
        super(TestTracingMiddlewareEnabled, self).setUp()
        tracing.register_opts(CONF)
        CONF.set_override('enabled', True, group='tracing')

        if not _HAS_OTEL:
            self._otel_mocks, self._otel_root = _create_otel_mocks()
            self._original_modules = {}
            for name, mod in self._otel_mocks.items():
                self._original_modules[name] = sys.modules.get(name)
                sys.modules[name] = mod

        self.mock_tracer = mock.MagicMock()
        self.mock_span = mock.MagicMock()
        self.mock_tracer.start_span.return_value = self.mock_span
        self.mock_propagator = mock.MagicMock()
        self.mock_propagator.extract.return_value = mock.MagicMock()

        if _HAS_OTEL:
            patcher_trace = mock.patch(
                'opentelemetry.trace.get_tracer',
                return_value=self.mock_tracer)
            patcher_propagator = mock.patch(
                'opentelemetry.propagate.get_global_textmap',
                return_value=self.mock_propagator)
            patcher_trace.start()
            patcher_propagator.start()
            self.addCleanup(patcher_trace.stop)
            self.addCleanup(patcher_propagator.stop)
        else:
            otel = self._otel_root
            otel.trace.get_tracer.return_value = self.mock_tracer
            otel.propagate.get_global_textmap.return_value = (
                self.mock_propagator)

        from nova.api.middleware import tracing as tracing_mw
        importlib.reload(tracing_mw)
        app = webob.Response('OK')
        self.middleware = tracing_mw.TracingMiddleware(app)

    def tearDown(self):
        if not _HAS_OTEL:
            for name in self._otel_mocks:
                if self._original_modules[name] is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = self._original_modules[name]
        super(TestTracingMiddlewareEnabled, self).tearDown()

    def test_tracing_enabled(self):
        self.assertTrue(self.middleware._tracing_enabled)

    def test_process_request_creates_span(self):
        if _HAS_OTEL:
            with mock.patch('opentelemetry.context.attach') as mock_attach, \
                 mock.patch('opentelemetry.trace.set_span_in_context') \
                 as mock_set_span:
                mock_attach.return_value = mock.MagicMock()
                mock_set_span.return_value = mock.MagicMock()
                req = webob.Request.blank('/v2.1/servers')
                req.method = 'GET'
                result = self.middleware.process_request(req)
        else:
            otel = self._otel_root
            otel.context.attach.return_value = mock.MagicMock()
            otel.trace.set_span_in_context.return_value = mock.MagicMock()
            req = webob.Request.blank('/v2.1/servers')
            req.method = 'GET'
            result = self.middleware.process_request(req)
        self.assertIsNone(result)
        self.mock_tracer.start_span.assert_called_once()
        call_args = self.mock_tracer.start_span.call_args
        self.assertEqual('HTTP GET /v2.1/servers', call_args[0][0])
        self.assertIn('otel.span', req.environ)
        self.assertIn('otel.token', req.environ)

    def test_process_response_sets_status_code(self):
        req = webob.Request.blank('/v2.1/servers')
        token = mock.MagicMock()
        req.environ['otel.span'] = self.mock_span
        req.environ['otel.token'] = token
        resp = webob.Response(status=200)
        resp.request = req
        self.mock_propagator.inject.return_value = None

        if _HAS_OTEL:
            with mock.patch('opentelemetry.context.detach') as mock_detach:
                result = self.middleware.process_response(resp)
                mock_detach.assert_called_once_with(token)
        else:
            otel = self._otel_root
            result = self.middleware.process_response(resp)
            otel.context.detach.assert_called_once_with(token)

        self.mock_span.set_attribute.assert_any_call('http.status_code', 200)
        self.mock_span.end.assert_called_once()
        self.assertEqual(resp, result)

    def test_process_response_error_status(self):
        req = webob.Request.blank('/v2.1/servers')
        req.environ['otel.span'] = self.mock_span
        req.environ['otel.token'] = mock.MagicMock()
        resp = webob.Response(status=500)
        resp.request = req
        self.mock_propagator.inject.return_value = None

        if _HAS_OTEL:
            with mock.patch('opentelemetry.context.detach'):
                self.middleware.process_response(resp)
            from opentelemetry.trace import StatusCode
            self.mock_span.set_status.assert_called_once_with(
                StatusCode.ERROR, 'HTTP 500')
        else:
            otel = self._otel_root
            self.middleware.process_response(resp)
            self.mock_span.set_status.assert_called_once_with(
                'ERROR', 'HTTP 500')
