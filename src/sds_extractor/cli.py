from pathlib import Path

import typer

from .pipeline import run

app = typer.Typer(add_completion=False, help="Extract product data from SDS PDFs.")


@app.command()
def main(
    input_dir: Path = typer.Argument(Path("data"), help="Folder with SDS PDFs"),
    out: Path = typer.Option(Path("output"), help="Output folder"),
    logs: Path = typer.Option(Path("logs"), help="Log folder"),
    llm: bool = typer.Option(False, help="Use local LLM (Ollama) fallback for ambiguous trade names"),
    model: str = typer.Option("qwen2.5:7b-instruct", help="Ollama model tag"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    records = run(input_dir, out, logs, use_llm=llm, llm_model=model, verbose=verbose)
    bad = [r for r in records if r.status == "failed"]
    raise typer.Exit(code=1 if bad else 0)


if __name__ == "__main__":
    app()
