from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


def _most_frequent(values: pd.Series):
    mode = values.dropna().mode()
    return mode.iloc[0] if not mode.empty else "__missing__"


def _cohort_filter_mask(series: pd.Series, rule: dict) -> pd.Series:
    operator = rule["operator"]
    if operator == "is_null":
        return series.isna()
    if operator == "not_null":
        return series.notna()
    if rule.get("numeric"):
        values = pd.to_numeric(series, errors="coerce")
        target = float(rule["value"])
        comparisons = {
            "eq": values.eq(target), "ne": values.ne(target),
            "gt": values.gt(target), "gte": values.ge(target),
            "lt": values.lt(target), "lte": values.le(target),
        }
    else:
        values = series.astype("string")
        target = str(rule["value"])
        comparisons = {"eq": values.eq(target), "ne": values.ne(target)}
    if operator not in comparisons:
        raise ValueError(f"Operatore filtro non supportato: {operator}.")
    return comparisons[operator].fillna(False)


def apply_row_preprocessing(
    df: pd.DataFrame,
    config: dict,
    time_col: str,
    event_col: str,
    event_value: object,
    features: list[str],
    seed: int,
) -> tuple[pd.DataFrame, object, dict]:
    """Apply deterministic row-level transforms before the train/test split."""
    prep = config or {}
    audit = {"rows_uploaded": int(len(df)), "mapped_values": {}, "aggregation": None,
             "cohort_filtering": None}
    mappings = prep.get("value_maps", {})
    for column, value_map in mappings.items():
        if column not in df.columns or not value_map:
            continue
        original = df[column]
        folded_map = {str(key).casefold(): value for key, value in value_map.items()}
        mapped = original.map(lambda value: value_map.get(str(value), folded_map.get(str(value).casefold(), value))
                              if not pd.isna(value) else value)
        audit["mapped_values"][column] = int((original.astype("string") != mapped.astype("string")).sum())
        if not pd.api.types.is_numeric_dtype(mapped):
            numeric_mapped = pd.to_numeric(mapped, errors="coerce")
            if int(mapped.notna().sum()) and int(numeric_mapped.notna().sum()) == int(mapped.notna().sum()):
                mapped = numeric_mapped
        df[column] = mapped
        if column == event_col:
            event_value = value_map.get(str(event_value), folded_map.get(str(event_value).casefold(), event_value))

    row_filters = prep.get("row_filters", [])
    if row_filters:
        before_filters = len(df)
        applied_filters = []
        for rule in row_filters:
            column = rule["column"]
            before_rule = len(df)
            mask = _cohort_filter_mask(df[column], rule)
            df = df.loc[mask].copy()
            applied_filters.append({"column": column, "operator": rule["operator"],
                                    "value": rule.get("value"), "rows_before": before_rule,
                                    "rows_after": int(len(df))})
        audit["cohort_filtering"] = {"logic": "AND", "rows_before": before_filters,
                                     "rows_after": int(len(df)), "rows_removed": before_filters-len(df),
                                     "conditions": applied_filters}

    before_valid = len(df)
    df[time_col] = pd.to_numeric(df[time_col], errors="coerce")
    df = df.dropna(subset=[time_col, event_col])
    df = df[df[time_col] > 0].copy()
    audit["rows_invalid_target_or_duration"] = int(before_valid - len(df))
    event_values = df[event_col].dropna().unique().tolist()
    if len(event_values) != 2:
        raise ValueError(f"La colonna evento deve avere due valori distinti prima dell'aggregazione; trovati {len(event_values)}.")
    numeric_event = pd.to_numeric(df[event_col], errors="coerce")
    try:
        df[event_col] = numeric_event.eq(float(event_value)).astype(int)
    except (TypeError, ValueError):
        df[event_col] = (df[event_col].astype("string").str.strip().str.casefold()
                         .eq(str(event_value).strip().casefold()).astype(int))
    event_value = 1

    aggregation = prep.get("aggregation", {})
    group_by = aggregation.get("group_by", [])
    if group_by:
        before = len(df)
        numeric_operation = aggregation.get("numeric", "mean")
        categorical_operation = aggregation.get("categorical", "first")
        time_operation = aggregation.get("time", "max")
        event_operation = aggregation.get("event", "max")
        specifications = {}
        for column in df.columns:
            if column in group_by:
                continue
            if column == time_col:
                specifications[column] = time_operation
            elif column == event_col:
                specifications[column] = event_operation
            elif pd.api.types.is_numeric_dtype(df[column]):
                specifications[column] = numeric_operation
            elif categorical_operation == "most_frequent":
                specifications[column] = _most_frequent
            else:
                specifications[column] = categorical_operation
        df = df.groupby(group_by, dropna=False, sort=False, as_index=False).agg(specifications)
        audit["aggregation"] = {"group_by": group_by, "rows_before": int(before), "rows_after": int(len(df))}
        df[time_col] = pd.to_numeric(df[time_col], errors="coerce")
        df = df.dropna(subset=[time_col, event_col])
        df = df[df[time_col] > 0].copy()

    rules = prep.get("column_rules") or {}
    if rules:
        numeric_rule = rules.get("numeric_imputation", {})
        categorical_rule = rules.get("categorical_imputation", {})
        numeric_drop = set(numeric_rule.get("columns", [])) if numeric_rule.get("method") == "drop" else set()
        categorical_drop = set(categorical_rule.get("columns", [])) if categorical_rule.get("method") == "drop" else set()
    else:
        numeric_drop = {column for column in features if prep.get("numeric_imputation") == "drop"}
        categorical_drop = {column for column in features if prep.get("categorical_imputation") == "drop"}
    drop_columns = [column for column in features if column in df.columns
                    and column in (set(numeric_drop) | set(categorical_drop))]
    if drop_columns:
        before = len(df)
        df = df.dropna(subset=drop_columns)
        audit["rows_dropped_missing_features"] = int(before - len(df))
        audit["missing_rows_dropped_from"] = drop_columns

    sampling = prep.get("sampling", {})
    sample_rows = sampling.get("rows")
    if sample_rows:
        if sample_rows > len(df):
            raise ValueError(f"La sotto-coorte richiesta ({sample_rows:,} righe) supera le {len(df):,} righe disponibili dopo il preprocessing.")
        stratified = sampling.get("stratified", bool(sampling.get("stratify_by")))
        stratify_by = sampling.get("stratify_by", []) if stratified else []
        missing = [column for column in stratify_by if column not in df.columns]
        if missing:
            raise ValueError("Variabili di stratificazione non trovate: " + ", ".join(missing))
        if stratified:
            df = _stratified_sample(df, sample_rows, stratify_by, int(sampling.get("numeric_bins", 5)), seed)
        else:
            df = df.sample(n=sample_rows, replace=False, random_state=seed).sort_index().copy()
        audit["sampling"] = {"rows_requested": int(sample_rows), "rows_selected": int(len(df)),
                             "stratified": stratified, "stratify_by": stratify_by,
                             "numeric_bins": int(sampling.get("numeric_bins", 5)) if stratified else None}
    audit["rows_preprocessed"] = int(len(df))
    return df, event_value, audit


def _stratified_sample(df: pd.DataFrame, n: int, columns: list[str], bins: int, seed: int) -> pd.DataFrame:
    if n == len(df):
        return df.copy()
    if not columns:
        return df.sample(n=n, random_state=seed).sort_index()
    strata = pd.DataFrame(index=df.index)
    for index, column in enumerate(columns):
        values = df[column]
        if pd.api.types.is_numeric_dtype(values) and values.nunique(dropna=True) > 20:
            try:
                values = pd.qcut(values, q=bins, labels=False, duplicates="drop")
            except ValueError:
                pass
        strata[f"s{index}"] = values.astype("string").fillna("__missing__").reset_index(drop=True).to_numpy()
    keys = pd.Series(list(map(tuple, strata.to_numpy())), index=np.arange(len(df)))
    codes, unique = pd.factorize(keys, sort=True)
    positions = [np.flatnonzero(codes == code) for code in range(len(unique))]
    sizes = np.asarray([len(group) for group in positions], dtype=int)
    group_count = len(positions)
    if n < group_count:
        raise ValueError(f"La sotto-coorte di {n:,} righe è troppo piccola per rappresentare {group_count:,} strati. Riduci le variabili/quantili o aumenta la numerosità.")
    allocation = np.ones(group_count, dtype=int)
    remaining = n - group_count
    capacities = sizes - 1
    if remaining and capacities.sum():
        exact = remaining * capacities / capacities.sum()
        extra = np.floor(exact).astype(int)
        allocation += extra
        left = remaining - int(extra.sum())
        order = np.argsort(-(exact - extra), kind="stable")
        for group in order:
            if left <= 0:
                break
            if allocation[group] < sizes[group]:
                allocation[group] += 1
                left -= 1
    rng = np.random.default_rng(seed)
    selected = np.concatenate([rng.choice(group, size=count, replace=False) for group, count in zip(positions, allocation)])
    return df.iloc[np.sort(selected)].copy()


@dataclass
class SurvivalPreprocessor:
    numeric_imputation: str = "none"
    categorical_imputation: str = "none"
    numeric_constant: float = 0.0
    categorical_constant: str = "__missing__"
    categorical_encoding: str = "none"
    scaling: str = "none"
    column_rules: dict | None = None

    def _methods_for(self, key: str, default: str, columns: list[str]) -> dict[str, str]:
        rules = getattr(self, "column_rules", None) or {}
        rule = rules.get(key)
        if rule is None:
            return {column: default for column in columns}
        method = rule.get("method", "none")
        selected = set(rule.get("columns", []))
        return {column: method if column in selected else "none" for column in columns}

    def fit(self, frame: pd.DataFrame):
        from sklearn.preprocessing import MinMaxScaler, OneHotEncoder, RobustScaler, StandardScaler

        self.input_features_ = list(frame.columns)
        self.numeric_columns_ = [c for c in frame.columns if pd.api.types.is_numeric_dtype(frame[c])]
        self.categorical_columns_ = [c for c in frame.columns if c not in self.numeric_columns_]
        self.numeric_imputation_by_column_ = self._methods_for(
            "numeric_imputation", self.numeric_imputation, self.numeric_columns_)
        self.categorical_imputation_by_column_ = self._methods_for(
            "categorical_imputation", self.categorical_imputation, self.categorical_columns_)
        self.encoding_by_column_ = self._methods_for(
            "categorical_encoding", self.categorical_encoding, self.categorical_columns_)
        self.scaling_by_column_ = self._methods_for("scaling", self.scaling, self.numeric_columns_)

        self.numeric_fill_ = {}
        for column in self.numeric_columns_:
            values = pd.to_numeric(frame[column], errors="coerce")
            method = self.numeric_imputation_by_column_[column]
            if values.isna().any() and method == "none":
                raise ValueError(
                    f"La feature numerica '{column}' contiene {int(values.isna().sum())} valori mancanti. "
                    "Seleziona un metodo per questa colonna oppure aggiungi un criterio di inclusione 'non mancante'."
                )
            if values.isna().any() and method == "drop":
                raise ValueError(f"La feature '{column}' contiene ancora valori mancanti dopo la rimozione delle righe.")
            if method == "mean":
                fill = values.mean()
            elif method == "constant":
                fill = self.numeric_constant
            elif method in {"median", "drop"}:
                fill = values.median()
            else:
                fill = None
            self.numeric_fill_[column] = float(fill) if pd.notna(fill) else float(self.numeric_constant)

        self.categorical_fill_ = {}
        for column in self.categorical_columns_:
            method = self.categorical_imputation_by_column_[column]
            if frame[column].isna().any() and method == "none":
                raise ValueError(
                    f"La feature categorica '{column}' contiene valori mancanti. "
                    "Seleziona un metodo per questa colonna oppure aggiungi un criterio di inclusione 'non mancante'."
                )
            if frame[column].isna().any() and method == "drop":
                raise ValueError(f"La feature '{column}' contiene ancora valori mancanti dopo la rimozione delle righe.")
            if method == "constant":
                self.categorical_fill_[column] = self.categorical_constant
            elif method in {"most_frequent", "drop"}:
                self.categorical_fill_[column] = _most_frequent(frame[column])
            else:
                self.categorical_fill_[column] = None

        self.onehot_columns_ = [c for c in self.categorical_columns_ if self.encoding_by_column_[c] == "onehot"]
        self.ordinal_columns_ = [c for c in self.categorical_columns_ if self.encoding_by_column_[c] == "ordinal"]
        unencoded = [c for c in self.categorical_columns_ if self.encoding_by_column_[c] == "none"]
        if unencoded:
            raise ValueError(
                "Codifica mancante per le colonne categoriche: " + ", ".join(unencoded[:8])
                + ". Scegli OneHotEncoder o OrdinalEncoder per ciascuna colonna."
            )

        self.encoder_ = None
        self.onehot_output_columns_ = []
        if self.onehot_columns_:
            self.encoder_ = OneHotEncoder(handle_unknown="ignore", sparse_output=False, max_categories=100)
            self.encoder_.fit(self._categorical_frame(frame, self.onehot_columns_))
            self.onehot_output_columns_ = list(self.encoder_.get_feature_names_out(self.onehot_columns_))

        self.ordinal_maps_ = {}
        for column in self.ordinal_columns_:
            values = self._filled_category(frame[column], column).unique().tolist()
            values = sorted(values, key=str)
            self.ordinal_maps_[column] = {value: i for i, value in enumerate(values)}

        scaler_types = {"standard": StandardScaler, "minmax": MinMaxScaler, "robust": RobustScaler}
        self.scalers_ = {}
        self.scale_factors_ = {}
        numeric = self._numeric_frame(frame)
        for method, scaler_type in scaler_types.items():
            columns = [c for c in self.numeric_columns_ if self.scaling_by_column_[c] == method]
            if not columns:
                continue
            scaler = scaler_type().fit(numeric[columns].to_numpy(dtype=float))
            self.scalers_[method] = (columns, scaler)
            for column, scale in zip(columns, scaler.scale_):
                self.scale_factors_[column] = float(scale) if np.isfinite(scale) and abs(float(scale)) > 1e-12 else 1.0
        # Keep the legacy attribute available to old readers; the new implementation
        # uses scale_factors_ because different columns may use different scalers.
        self.scaler_ = None
        self.categorical_output_columns_ = self.onehot_output_columns_ + self.ordinal_columns_
        self.output_features_ = self.numeric_columns_ + self.categorical_output_columns_
        return self

    def transform(self, frame: pd.DataFrame) -> pd.DataFrame:
        # Existing run artifacts may contain a pre-column-rules preprocessor.
        if not hasattr(self, "numeric_imputation_by_column_"):
            return self._legacy_transform(frame)

        missing_numeric = [column for column in self.numeric_columns_
                           if self.numeric_imputation_by_column_[column] == "none"
                           and pd.to_numeric(frame[column], errors="coerce").isna().any()]
        if missing_numeric:
            raise ValueError("Valori numerici mancanti in: " + ", ".join(missing_numeric[:8])
                             + ". Imposta il metodo per queste colonne.")
        missing_categorical = [column for column in self.categorical_columns_
                               if self.categorical_imputation_by_column_[column] == "none"
                               and frame[column].isna().any()]
        if missing_categorical:
            raise ValueError("Valori categorici mancanti in: " + ", ".join(missing_categorical[:8])
                             + ". Imposta il metodo per queste colonne.")

        numeric = self._numeric_frame(frame)
        for columns, scaler in self.scalers_.values():
            numeric.loc[:, columns] = scaler.transform(numeric[columns].to_numpy(dtype=float))

        parts = [numeric]
        if self.onehot_columns_:
            encoded = self.encoder_.transform(self._categorical_frame(frame, self.onehot_columns_))
            parts.append(pd.DataFrame(encoded, index=frame.index, columns=self.onehot_output_columns_))
        if self.ordinal_columns_:
            ordinal = pd.DataFrame(index=frame.index)
            for column in self.ordinal_columns_:
                values = self._filled_category(frame[column], column)
                ordinal[column] = values.map(self.ordinal_maps_[column]).fillna(-1).astype(float)
            parts.append(ordinal)
        return pd.concat(parts, axis=1).reindex(columns=self.output_features_).astype(float)

    def _legacy_transform(self, frame: pd.DataFrame) -> pd.DataFrame:
        if self.numeric_imputation == "none":
            missing_numeric = [column for column in self.numeric_columns_
                               if pd.to_numeric(frame[column], errors="coerce").isna().any()]
            if missing_numeric:
                raise ValueError("Il set di valutazione contiene valori numerici mancanti in: " + ", ".join(missing_numeric[:8]))
        if self.categorical_imputation == "none":
            missing_categorical = [column for column in self.categorical_columns_ if frame[column].isna().any()]
            if missing_categorical:
                raise ValueError("Il set di valutazione contiene valori categorici mancanti in: " + ", ".join(missing_categorical[:8]))
        numeric = self._numeric_frame(frame)
        if getattr(self, "scaler_", None) is not None:
            numeric.loc[:, :] = self.scaler_.transform(numeric.to_numpy(dtype=float))
        if self.categorical_columns_ and self.categorical_encoding == "onehot":
            encoded = self.encoder_.transform(self._categorical_frame(frame))
            categorical = pd.DataFrame(encoded, index=frame.index, columns=self.categorical_output_columns_)
        elif self.categorical_columns_ and self.categorical_encoding == "ordinal":
            categorical = pd.DataFrame(index=frame.index)
            for column in self.categorical_columns_:
                values = self._filled_category(frame[column], column)
                categorical[column] = values.map(self.ordinal_maps_[column]).fillna(-1).astype(float)
        else:
            categorical = pd.DataFrame(index=frame.index)
        return pd.concat([numeric, categorical], axis=1).reindex(columns=self.output_features_).astype(float)

    def fit_transform(self, frame: pd.DataFrame) -> pd.DataFrame:
        return self.fit(frame).transform(frame)

    def _numeric_frame(self, frame: pd.DataFrame) -> pd.DataFrame:
        output = pd.DataFrame(index=frame.index)
        for column in self.numeric_columns_:
            values = pd.to_numeric(frame[column], errors="coerce")
            fill_value = self.numeric_fill_[column]
            output[column] = (values if fill_value is None else values.fillna(fill_value)).astype(float)
        return output

    def _filled_category(self, values: pd.Series, column: str) -> pd.Series:
        fill = self.categorical_fill_[column]
        output = values.astype("string")
        if fill is not None:
            output = output.fillna(str(fill))
        return output.astype(str)

    def _categorical_frame(self, frame: pd.DataFrame, columns: list[str] | None = None) -> pd.DataFrame:
        columns = self.categorical_columns_ if columns is None else columns
        return pd.DataFrame({column: self._filled_category(frame[column], column)
                             for column in columns}, index=frame.index)
