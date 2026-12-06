"""Controlled resident-input inference; optional hardware imports stay lazy."""

import importlib
from typing import Any

import numpy as np

from datacenter_simulator.gpu_benchmark import _digest, prepare_digits
from datacenter_simulator.workstation_benchmark.plan import digest, model_manifest

PROMPT = (
    "Explain how a data center schedules inference requests while respecting an electrical "
    "power budget. Discuss GPU energy, completed work, cooling, latency and measurement. "
)


class ControlledWorkload:
    """One instance loads weights once; each case uses a frozen output reference.

    The completion contract includes output verification inside the measured
    window. CPU preprocessing, loading, tokenization and warmup are excluded.
    No claim about language-model semantic accuracy is made by token equality.
    """

    def __init__(self, plan: dict[str, Any], cuda_device: int) -> None:
        self.plan = plan
        self.torch: Any = importlib.import_module("torch")
        torch = self.torch
        self.device = torch.device(f"cuda:{cuda_device}")
        self.references: dict[str, Any] = {}
        self.inputs: dict[str, Any] = {}
        self.reference_hashes: dict[str, str] = {}
        self.input_hashes: dict[str, str] = {}
        self.cases = {case["case_id"]: case for case in plan["cases"]}
        self.data: dict[str, Any] = {}
        self.model: Any = None
        self.tokenizer: Any = None
        self.weights: Any = None
        self.bias: Any = None
        self.generation: Any = None
        if plan["profile"] == "digits":
            self._prepare_digits()
        else:
            self._prepare_llm()
        torch.cuda.synchronize(self.device)

    def _prepare_digits(self) -> None:
        torch = self.torch
        self.data = prepare_digits()
        self.weights = torch.as_tensor(self.data["weights"], device=self.device)
        self.bias = torch.as_tensor(self.data["bias"], device=self.device)
        with torch.inference_mode():
            for identity, case in self.cases.items():
                n = case["batch_size"]
                cpu = self.data["inputs"][:n]
                self.inputs[identity] = torch.as_tensor(cpu, device=self.device)
                output = self.inputs[identity] @ self.weights.T + self.bias
                observed = output.cpu().numpy()
                reference = self.data["reference_logits"][:n]
                if not np.allclose(observed, reference, rtol=1e-4, atol=1e-4) or not np.array_equal(
                    observed.argmax(axis=1), reference.argmax(axis=1)
                ):
                    raise RuntimeError("GPU logits failed the fixed CPU digits reference")
                self.references[identity] = output.detach().clone()
                self.reference_hashes[identity] = _digest(observed)
                self.input_hashes[identity] = _digest(cpu)
        self.identity = {
            "workload": "sklearn-digits-logistic-v1",
            "dataset_sha256": self.data["dataset_sha256"],
            "weights_sha256": self.data["weights_sha256"],
            "inputs_sha256": self.input_hashes,
        }
        self.quality = {
            "gate": (
                "CPU held-out accuracy>=0.90; GPU logits allclose and predictions equal CPU; "
                "exact GPU repeat outputs"
            ),
            "cpu_accuracy": self.data["accuracy"],
            "reference_predictions_sha256": self.data["reference_predictions_sha256"],
            "gpu_reference_sha256": self.reference_hashes,
        }

    def _prepare_llm(self) -> None:
        torch = self.torch
        transformers: Any = importlib.import_module("transformers")
        location = self.plan["model"]["path"]
        manifest = model_manifest(location)
        self.tokenizer = transformers.AutoTokenizer.from_pretrained(
            location, local_files_only=True, trust_remote_code=False
        )
        self.model = transformers.AutoModelForCausalLM.from_pretrained(
            location,
            local_files_only=True,
            trust_remote_code=False,
            use_safetensors=True,
            torch_dtype=torch.float16,
            attn_implementation="eager",
        ).to(self.device)
        self.model.eval()
        pad = self.tokenizer.pad_token_id
        if pad is None:
            pad = self.tokenizer.eos_token_id
        if pad is None:
            raise RuntimeError("tokenizer requires a pad or EOS token for controlled generation")
        self.generation = transformers.GenerationConfig(
            do_sample=False,
            num_beams=1,
            use_cache=True,
            eos_token_id=None,
            forced_eos_token_id=None,
            pad_token_id=pad,
            bos_token_id=self.tokenizer.bos_token_id,
        )
        prompt = self.tokenizer.encode(PROMPT, add_special_tokens=False)
        if not prompt:
            raise RuntimeError("empty tokenized prompt")
        with torch.inference_mode():
            for identity, case in self.cases.items():
                count = case["input_tokens"]
                tokens = (prompt * ((count // len(prompt)) + 1))[:count]
                input_ids = torch.tensor(
                    [tokens] * case["batch_size"], dtype=torch.long, device=self.device
                )
                self.inputs[identity] = input_ids
                output = self._generate(identity)
                if tuple(output.shape) != (case["batch_size"], count + case["new_tokens"]):
                    raise RuntimeError(
                        "reference generation did not complete the exact token budget"
                    )
                self.references[identity] = output.detach().clone()
                self.reference_hashes[identity] = _digest(output.cpu().numpy())
                self.input_hashes[identity] = _digest(input_ids.cpu().numpy())
        self.identity = {
            "workload": "local-causal-lm-greedy-v1",
            "model_id": manifest["model_id"],
            "revision": manifest["revision"],
            "artifacts_sha256": manifest["artifacts_sha256"],
            "prompt_text_sha256": digest(PROMPT),
            "input_tokens_sha256": self.input_hashes,
            "generation": self.generation.to_dict(),
            "attention": "eager",
            "cache": "fresh KV cache for each batch; cache used within each generation",
        }
        self.quality = {
            "gate": (
                "exact output token length and equality to a fixed premeasurement GPU reference"
            ),
            "semantic_quality": "not assessed; this is a controlled inference benchmark",
            "gpu_reference_sha256": self.reference_hashes,
        }

    def _generate(self, identity: str) -> Any:
        inputs = self.inputs[identity]
        case = self.cases[identity]
        return self.model.generate(
            input_ids=inputs,
            attention_mask=self.torch.ones_like(inputs),
            generation_config=self.generation,
            max_new_tokens=case["new_tokens"],
            min_new_tokens=case["new_tokens"],
        )

    def step(self, identity: str) -> tuple[int, int, bool]:
        """Return attempted images/sequences, generated tokens and exact validity."""
        torch = self.torch
        case = self.cases[identity]
        with torch.inference_mode():
            if case["workload_kind"] == "digits":
                output = self.inputs[identity] @ self.weights.T + self.bias
            else:
                output = self._generate(identity)
            torch.cuda.synchronize(self.device)
            valid = bool(torch.equal(output, self.references[identity]))
        tokens = case["batch_size"] * case.get("new_tokens", 0) if valid else 0
        return int(case["batch_size"]), int(tokens), valid

    def synchronize(self) -> None:
        self.torch.cuda.synchronize(self.device)
