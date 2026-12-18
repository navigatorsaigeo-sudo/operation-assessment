#!/usr/bin/env python3
from pathlib import Path
import argparse
import csv
from decision_engine import HazardDecisionEngine, load_csv, load_json, save_json


def main():
    parser = argparse.ArgumentParser(description="Run the agriculture climate hazard decision engine.")
    parser.add_argument("--forecast", default="sample_forecast_15day.csv")
    parser.add_argument("--context", default="sample_context.json")
    parser.add_argument("--rules", default="rules.yaml")
    parser.add_argument("--overrides", default="component_overrides.yaml")
    parser.add_argument("--output", default="outputs/results.json")
    parser.add_argument("--summary", default="outputs/summary.csv")
    args = parser.parse_args()
    base = Path(__file__).resolve().parent

    def resolve(value):
        path = Path(value)
        return path if path.is_absolute() else base / path

    engine = HazardDecisionEngine(resolve(args.rules), resolve(args.overrides))
    rows = load_csv(resolve(args.forecast))
    context = load_json(resolve(args.context))
    results = engine.evaluate_forecast_rows(rows, context)
    output = resolve(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    save_json(results, output)
    summary = resolve(args.summary)
    summary.parent.mkdir(parents=True, exist_ok=True)
    with summary.open("w", newline="", encoding="utf-8") as handle:
        fields = [
            "forecast_time", "component_id", "component_name", "forecast_use", "final_decision",
            "final_score", "background_score", "controlling_score", "composite_score",
            "primary_type", "primary_trigger", "confidence", "recommended_action",
        ]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for day in results:
            for component in day["components"]:
                writer.writerow({
                    "forecast_time": day["forecast_time"],
                    "component_id": component["component_id"],
                    "component_name": component["component_name"],
                    "forecast_use": component["forecast_use"],
                    "final_decision": component["final_decision"],
                    "final_score": component["final_score"],
                    "background_score": component["background_score"],
                    "controlling_score": component["controlling_score"],
                    "composite_score": component["composite_score"],
                    "primary_type": component["primary_trigger"]["type"],
                    "primary_trigger": component["primary_trigger"]["name"],
                    "confidence": component["assessment"]["confidence"],
                    "recommended_action": component["recommended_action"],
                })
    print(f"Wrote {output}")
    print(f"Wrote {summary}")
    print(
        f"First forecast overall: {results[0]['overall_site_decision']} "
        f"({results[0]['overall_site_score']}) controlled by {results[0]['controlling_component']}"
    )


if __name__ == "__main__":
    main()
