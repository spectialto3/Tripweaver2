"""Provider wire compatibility without weakening domain validation."""
from copy import copy, deepcopy
import re
from urllib.parse import urlsplit

from agents.agent_output import AgentOutputSchemaBase
from agents.exceptions import ModelBehaviorError
from agents.models.interface import Model
from agents.models.openai_provider import OpenAIProvider
from agents.tool import FunctionTool, WebSearchTool
from openai import BadRequestError, APIStatusError
from pydantic import TypeAdapter, ValidationError

from ..config import get_settings
from ..application.model_budget import admit_request, request_phase, phase_remaining, token_estimate, IncompleteModelOutput, ModelRequestBudgetExceeded


class UsageAwareResponses:
    """Capture billable terminal usage before the SDK rejects incomplete JSON."""
    def __init__(self, original, context):
        self.original, self.context = original, context

    def __getattr__(self, name):
        return getattr(self.original, name)

    async def create(self, **kwargs):
        c = self.context
        phase = getattr(c, "model_phase", "repair")
        span = getattr(c, "model_request_span", None)
        response = await self.original.create(**kwargs)
        if not kwargs.get("stream") and getattr(response, "status", None) in ("incomplete", "failed"):
            usage = getattr(response, "usage", None)
            if usage is not None:
                c.repository.record_model_usage(c.task_run_id, c.lease, usage.input_tokens, usage.output_tokens,
                    get_settings().model_token_budget, phase=phase,
                    cached_tokens=getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", 0) or 0,
                    reasoning_tokens=getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", 0) or 0,
                    enforce_limit=False)
            reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
            c.repository.telemetry(c.task_run_id, c.lease, "model_output_incomplete", {
                "phase": phase, "status": response.status,
                "reason": reason if reason in ("max_output_tokens", "content_filter") else "PROVIDER_TERMINAL",
                "input_tokens": getattr(usage, "input_tokens", 0), "output_tokens": getattr(usage, "output_tokens", 0)})
            if span:
                # This exception prevents the SDK's on_llm_end hook. Close the
                # exact original span using usage already charged above.
                state = "INCOMPLETE" if response.status == "incomplete" else "ERROR"
                span["finish"](state, usage)
            # Never parse or save a truncated decision, and never retry it as a tool call.
            raise IncompleteModelOutput("模型未返回完整结构化结果，实际用量已记录")
        return response


class UsageAwareClient:
    def __init__(self, original, context):
        self.original, self.context = original, context
        self.responses = UsageAwareResponses(original.responses, context)

    def __getattr__(self, name):
        return getattr(self.original, name)

    def with_options(self, **kwargs):
        return UsageAwareClient(self.original.with_options(**kwargs), self.context)


class ModelConfigurationError(RuntimeError):
    code = "MODEL_REQUEST_INCOMPATIBLE"

    def __init__(self, error):
        super().__init__("模型拒绝请求格式，请检查模型能力与结构化输出配置")
        body = error.body if isinstance(error.body, dict) else {}
        body = body.get("error", body)
        self.diagnostic = {"http_status": error.status_code}
        for key in ("code", "param", "type"):
            value = body.get(key)
            if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.\[\]-]{1,100}", value):
                self.diagnostic[key] = value


class ModelBalanceError(RuntimeError):
    code = "MODEL_BALANCE_INSUFFICIENT"

    def __init__(self):
        super().__init__("模型服务账户余额不足，请充值后再试")
        self.diagnostic = {"http_status": 402}


def provider_schema(schema, *, portable=True):
    value = deepcopy(schema)
    def walk(node):
        if isinstance(node, dict):
            # Pydantic titles repeat field/type names on every request. They
            # are annotations; required fields, types and validators stay intact.
            node.pop("title", None)
            if portable and node.get("format") not in (None, "email", "hostname", "ipv4", "ipv6", "uuid"):
                node.pop("format", None)
            for key, child in node.items():
                if key in ("properties", "$defs", "definitions", "patternProperties", "dependentSchemas"):
                    # These dictionaries contain property names, including a
                    # legitimate field named 'title', rather than annotations.
                    for field_schema in child.values():
                        walk(field_schema)
                elif key not in ("enum", "const", "default", "examples"):
                    walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)
    walk(value)
    return value


class WireOutputSchema(AgentOutputSchemaBase):
    def __init__(self, original, portable, on_error=None):
        self.original, self.portable, self.on_error = original, portable, on_error

    def is_plain_text(self):
        return self.original.is_plain_text()

    def name(self):
        return self.original.name()

    def json_schema(self):
        return provider_schema(self.original.json_schema(), portable=self.portable)

    def is_strict_json_schema(self):
        return self.original.is_strict_json_schema()

    def validate_json(self, json_str):
        output_type = getattr(self.original, "output_type", None)
        if output_type is not None:
            try:
                TypeAdapter(output_type).validate_json(json_str, strict=True)
            except ValidationError as error:
                allowed = set()
                def property_names(node):
                    if isinstance(node, dict):
                        allowed.update(node.get("properties", {}))
                        for value in node.values():
                            property_names(value)
                    elif isinstance(node, list):
                        for value in node:
                            property_names(value)
                property_names(self.original.json_schema())
                issues = [{"path": ".".join(str(x) if isinstance(x, int) or x in allowed else "[unexpected_field]" for x in e["loc"]), "type": e["type"]}
                          for e in error.errors(include_input=False, include_url=False)[:12]]
                if self.on_error:
                    self.on_error(issues)
                raise ModelBehaviorError("模型输出不符合字段契约：" + str(issues)) from None
        return self.original.validate_json(json_str)


class ProviderModel(Model):
    def __init__(self, inner, portable=True, context=None):
        from agents.models.openai_responses import OpenAIResponsesModel
        if context is not None and isinstance(inner, OpenAIResponsesModel):
            # The provider's shared AsyncOpenAI client must not carry another run's context.
            inner = copy(inner)
            inner._client = UsageAwareClient(inner._get_client(), context)
        self.inner, self.portable, self.context = inner, portable, context

    def output_error(self, issues):
        if self.context is not None:
            c = self.context
            c.repository.telemetry(c.task_run_id, c.lease, "model_output_error", {"issues": issues})
            c.repository.update_workflow(c.task_run_id, c.lease, last_model_output_issues=issues)

    def arguments(self, args, kwargs):
        # The SDK passes its positional protocol, preserving custom test models.
        args = list(args)
        if len(args) > 3:
            args[3] = self.tools(args[3])
        elif "tools" in kwargs:
            kwargs["tools"] = self.tools(kwargs["tools"])
        if len(args) > 4 and args[4] is not None:
            args[4] = WireOutputSchema(args[4], self.portable, self.output_error)
        elif kwargs.get("output_schema") is not None:
            kwargs["output_schema"] = WireOutputSchema(kwargs["output_schema"], self.portable, self.output_error)
        return args, kwargs

    def tools(self, tools):
        result = []
        for tool in tools:
            if self.portable and isinstance(tool, WebSearchTool):
                continue
            if isinstance(tool, FunctionTool):
                tool = copy(tool)
                tool.params_json_schema = provider_schema(tool.params_json_schema, portable=self.portable)
            result.append(tool)
        return result

    async def get_response(self, *args, **kwargs):
        args, kwargs = self.arguments(args, kwargs)
        args, kwargs = self.admit(args, kwargs)
        try:
            return await self.inner.get_response(*args, **kwargs)
        except BadRequestError as error:
            raise ModelConfigurationError(error) from error
        except APIStatusError as error:
            if error.status_code == 402:
                raise ModelBalanceError() from error
            raise

    async def stream_response(self, *args, **kwargs):
        args, kwargs = self.arguments(args, kwargs)
        args, kwargs = self.admit(args, kwargs)
        try:
            async for event in self.inner.stream_response(*args, **kwargs):
                yield event
        except BadRequestError as error:
            raise ModelConfigurationError(error) from error
        except APIStatusError as error:
            if error.status_code == 402:
                raise ModelBalanceError() from error
            raise

    def admit(self, args, kwargs):
        if self.context is None:
            return args, kwargs
        def value(index, name, default=None):
            return args[index] if len(args) > index else kwargs.get(name, default)
        schema = value(4, "output_schema")
        tools = value(3, "tools", [])
        phase = request_phase(self.context, value(0, "system_instructions"))
        request = {"instructions": value(0, "system_instructions"), "input": value(1, "input"),
                   "tools": [{"name": t.name, "description": getattr(t, "description", ""),
                              "parameters": getattr(t, "params_json_schema", {})} for t in tools],
                   "output_schema": schema.json_schema() if schema else None}
        settings = copy(value(2, "model_settings"))
        if phase in ("repair", "quality"):
            from openai.types.shared import Reasoning
            settings.reasoning = Reasoning(effort=get_settings().model_repair_reasoning_effort)
            settings.max_tokens = min(settings.max_tokens or 5000, 5000)
        try:
            admitted = admit_request(self.context, request, phase=phase, requested_output=settings.max_tokens)
        except ModelRequestBudgetExceeded as error:
            c = self.context
            c.repository.telemetry(c.task_run_id, c.lease, "model_admission_refused", {
                "phase": phase, "estimated_input_tokens": error.estimated_input,
                "remaining_tokens": error.remaining, "phase_remaining_tokens": phase_remaining(c, phase),
                "estimated_components": {key: token_estimate(value) for key, value in request.items()},
                "estimate_kind": "CONSERVATIVE_CHARACTER_ESTIMATE"})
            raise
        settings.max_tokens = admitted.max_output_tokens
        if len(args) > 2:
            args[2] = settings
        else:
            kwargs["model_settings"] = settings
        self.context.model_phase = phase
        c = self.context
        c.repository.telemetry(c.task_run_id, c.lease, "model_admission", {
            "phase": phase, "estimated_input_tokens": admitted.estimated_input,
            "max_output_tokens": admitted.max_output_tokens, "remaining_tokens": admitted.remaining_tokens,
            "reserved_tokens": admitted.reserved_tokens, "estimate_kind": "CONSERVATIVE_CHARACTER_ESTIMATE"})
        return args, kwargs

    def get_retry_advice(self, request):
        return self.inner.get_retry_advice(request)

    async def close(self):
        await self.inner.close()


def configured_model(model=None, context=None):
    settings = get_settings()
    portable = urlsplit(settings.openai_base_url).hostname != "api.openai.com"
    if isinstance(model, ProviderModel):
        return model
    if not isinstance(model, Model):
        inner = OpenAIProvider(use_responses=True).get_model(model or settings.agent_model)
    else:
        inner = model
    return ProviderModel(inner, portable=portable, context=context)
