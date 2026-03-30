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
    mocks['opentelemetry'] = otel
    mocks['opentelemetry.trace'] = otel.trace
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
    mocks['opentelemetry.trace.propagation'] = otel.trace.propagation
    mocks['opentelemetry.exporter'] = otel.exporter
    mocks['opentelemetry.exporter.otlp'] = otel.exporter.otlp
    mocks['opentelemetry.exporter.otlp.proto'] = otel.exporter.otlp.proto
    mocks['opentelemetry.exporter.otlp.proto.http'] = (
        otel.exporter.otlp.proto.http)
    mocks['opentelemetry.exporter.otlp.proto.http.trace_exporter'] = (
        otel.exporter.otlp.proto.http.trace_exporter)
    mocks['opentelemetry.exporter.otlp.proto.grpc'] = (
        otel.exporter.otlp.proto.grpc)
    mocks['opentelemetry.exporter.otlp.proto.grpc.trace_exporter'] = (
        otel.exporter.otlp.proto.grpc.trace_exporter)
    mocks['opentelemetry.instrumentation'] = otel.instrumentation
    mocks['opentelemetry.instrumentation.sqlalchemy'] = (
        otel.instrumentation.sqlalchemy)

    return mocks


class TestTracingConfig(test.NoDBTestCase):
    def setUp(self):
        super(TestTracingConfig, self).setUp()
        tracing.register_opts(CONF)

    def test_default_config_values(self):
        self.assertFalse(CONF.tracing.enabled)
        self.assertEqual('http://localhost:4318', CONF.tracing.otlp_endpoint)
        self.assertEqual('http/protobuf', CONF.tracing.otlp_protocol)
        self.assertEqual('nova-api', CONF.tracing.service_name)
        self.assertEqual(1.0, CONF.tracing.sampling_rate)
        self.assertFalse(CONF.tracing.trace_sqlalchemy)
        self.assertTrue(CONF.tracing.insecure)

    def test_tracing_opts_registered(self):
        self.assertIn('tracing', CONF)

    def test_otlp_protocol_choices(self):
        self.flags(otlp_protocol='http/protobuf', group='tracing')
        self.assertEqual('http/protobuf', CONF.tracing.otlp_protocol)
        self.flags(otlp_protocol='grpc', group='tracing')
        self.assertEqual('grpc', CONF.tracing.otlp_protocol)


class TestInitTracing(test.NoDBTestCase):
    def setUp(self):
        super(TestInitTracing, self).setUp()
        tracing.register_opts(CONF)
        tracing._TRACER_PROVIDER = None
        if not _HAS_OTEL:
            self._otel_mocks = _create_otel_mocks()
            self._original_modules = {}
            for name, mod in self._otel_mocks.items():
                self._original_modules[name] = sys.modules.get(name)
                sys.modules[name] = mod
            # Reload tracing module so it picks up the mocked modules.
            importlib.reload(tracing)

    def tearDown(self):
        tracing._TRACER_PROVIDER = None
        if not _HAS_OTEL:
            for name in self._otel_mocks:
                if self._original_modules[name] is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = self._original_modules[name]
            importlib.reload(tracing)
        super(TestInitTracing, self).tearDown()

    def test_init_tracing_disabled(self):
        self.flags(enabled=False, group='tracing')
        tracing.init_tracing()
        self.assertIsNone(tracing._TRACER_PROVIDER)

    @mock.patch('nova.common.tracing._instrument_sqlalchemy')
    @mock.patch('nova.common.tracing._create_exporter')
    def test_init_tracing_enabled(self, mock_create_exporter,
                                  mock_instrument_sqla):
        mock_exporter = mock.MagicMock()
        mock_create_exporter.return_value = mock_exporter
        self.flags(enabled=True, group='tracing')
        self.flags(otlp_endpoint='http://tempo:4318', group='tracing')
        self.flags(service_name='test-nova', group='tracing')
        self.flags(sampling_rate=0.5, group='tracing')
        tracing.init_tracing()
        self.assertIsNotNone(tracing._TRACER_PROVIDER)
        mock_create_exporter.assert_called_once()
        mock_instrument_sqla.assert_not_called()

    @mock.patch('nova.common.tracing._instrument_sqlalchemy')
    @mock.patch('nova.common.tracing._create_exporter')
    def test_init_tracing_sqlalchemy_enabled(self, mock_create_exporter,
                                             mock_instrument_sqla):
        mock_create_exporter.return_value = mock.MagicMock()
        self.flags(enabled=True, group='tracing')
        self.flags(trace_sqlalchemy=True, group='tracing')
        tracing.init_tracing()
        mock_instrument_sqla.assert_called_once()

    @mock.patch('nova.common.tracing._create_exporter')
    def test_init_tracing_exporter_none_aborts(self, mock_create_exporter):
        mock_create_exporter.return_value = None
        self.flags(enabled=True, group='tracing')
        tracing.init_tracing()
        self.assertIsNone(tracing._TRACER_PROVIDER)


class TestShutdownTracing(test.NoDBTestCase):
    def setUp(self):
        super(TestShutdownTracing, self).setUp()
        tracing.register_opts(CONF)
        tracing._TRACER_PROVIDER = None

    def tearDown(self):
        tracing._TRACER_PROVIDER = None
        super(TestShutdownTracing, self).tearDown()

    def test_shutdown_when_not_initialized(self):
        tracing._TRACER_PROVIDER = None
        tracing.shutdown_tracing()
        self.assertIsNone(tracing._TRACER_PROVIDER)

    def test_shutdown_when_initialized(self):
        mock_provider = mock.MagicMock()
        tracing._TRACER_PROVIDER = mock_provider
        tracing.shutdown_tracing()
        mock_provider.shutdown.assert_called_once()
        self.assertIsNone(tracing._TRACER_PROVIDER)
