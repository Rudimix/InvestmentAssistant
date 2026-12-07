"""CPU-инференс предобученных прогнозов по локальным весам."""

from contextlib import redirect_stdout
import json
import sys


def predict(model, weights, history, months):
    import torch

    torch.set_num_threads(4)
    series = torch.tensor(history, dtype=torch.float32)
    with torch.inference_mode():
        if model == "chronos2":
            from chronos import Chronos2Pipeline

            engine = Chronos2Pipeline.from_pretrained(weights, device_map="cpu", local_files_only=True)
            quantiles, _ = engine.predict_quantiles(
                series.reshape(1, 1, -1), prediction_length=months, quantile_levels=[0.1, 0.5, 0.9],
                cross_learning=False,
            )
            result = quantiles[0][0].tolist()
        elif model == "timesfm25":
            from transformers import TimesFm2_5ModelForPrediction

            engine = TimesFm2_5ModelForPrediction.from_pretrained(
                weights, dtype=torch.float32, local_files_only=True,
            ).eval()
            output = engine(
                past_values=[series], forecast_context_len=64, truncate_negative=False, return_dict=True,
            )
            result = output.full_predictions[0, :months].index_select(-1, torch.tensor([1, 5, 9])).tolist()
        elif model == "ttm":
            from tsfm_public.models.tinytimemixer import TinyTimeMixerForPrediction

            engine = TinyTimeMixerForPrediction.from_pretrained(weights, local_files_only=True).eval()
            output = engine(past_values=series.reshape(1, -1, 1), freq_token=torch.zeros(1, dtype=torch.long))
            return [[None, point, None] for point in output.prediction_outputs[0, :months, 0].tolist()]
        else:
            raise ValueError("Unknown model")
    # Сохраняем медиану, ограничивая пересекающиеся границы её значением.
    return [[min(low, center), center, max(high, center)] for low, center, high in result]


if __name__ == "__main__":
    model_id, directory = sys.argv[1:]
    request = json.load(sys.stdin)
    with redirect_stdout(sys.stderr):
        response = predict(model_id, directory, request["history"], request["months"])
    json.dump(response, sys.stdout, allow_nan=False)
