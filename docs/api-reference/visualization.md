# 📊 Visualization API Reference

Package `kiwis.visualization` (`visualization/plots.py`): matplotlib helpers for publication-style figures.

> The pipeline does not call these functions: experiment scripts are asked not to plot (figures were not used and
> made the scripts longer), and the dashboard draws its own charts. They are kept for custom analyses.
> They need matplotlib (`pip install -e ".[experiments]"`).

| Function | Description |
|----------|-------------|
| `create_comparison_bar_chart(methods, values, title="Method Comparison", metric_name="Value", y_min=None, y_max=None)` | Grouped bar chart: `values` maps each series (e.g. a metric) to one value per method, in the order of `methods` |
| `create_learning_curve_plot(epochs, train_losses, val_losses=None, title="Learning Curves")` | Training (and validation) loss per epoch |
| `create_heatmap_visualization(data, labels_x=None, labels_y=None, title="Confusion Matrix", vmin=None, vmax=None)` | Annotated heatmap, e.g. a confusion matrix |
| `create_boxplot_figure(data, title="Result Distributions", metric_name="Score")` | Box plots of the per-run results of each method |
| `save_figure(fig, filename="figure.png", dpi=300)` | Save as PNG and SVG next to each other; returns the PNG path |

All `create_*` functions return a `matplotlib.figure.Figure`.

```python
from kiwis.visualization import create_boxplot_figure, save_figure

runs = state.execution_results["per_seed"]
data = {name: [r[name] for r in runs if name in r] for name in ("test_mae_proposed", "test_mae_baseline_rf")}
save_figure(create_boxplot_figure(data, title="MAE over 5 seeds", metric_name="MAE"), "mae_boxplot.png")
```
