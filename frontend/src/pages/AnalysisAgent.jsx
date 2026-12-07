import { useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import api from "../api";

// ------------------------------------------------------------
// Demo weather scenarios (sent to the backend as "research evidence")
// ------------------------------------------------------------

const SCENARIOS = {
  calm: {
    label: "Calm weather (demo)",
    note: "Light wind, clear visibility, no rain.",
    observations: {
      wind_speed_10m: 12,
      wind_gusts_10m: 16,
      visibility: 10000,
      precipitation: 0,
      weather_code: 1,
    },
  },
  storm: {
    label: "Thunderstorm what-if (demo)",
    note: "Strong gusts, low visibility, heavy rain, storm code.",
    observations: {
      wind_speed_10m: 48,
      wind_gusts_10m: 72,
      visibility: 700,
      precipitation: 14,
      weather_code: 95,
    },
  },
};

const STATUSES = [
  "SCHEDULED",
  "BOARDING",
  "DELAYED",
  "DEPARTED",
  "IN_AIR",
  "CANCELLED",
  "DIVERTED",
];

const SAMPLE_FLIGHTS = [
  { flight_number: "AI101", status: "SCHEDULED", delay_minutes: 0 },
  { flight_number: "6E202", status: "DELAYED", delay_minutes: 45 },
  { flight_number: "SG404", status: "DELAYED", delay_minutes: 95 },
  { flight_number: "UK303", status: "CANCELLED", delay_minutes: 0 },
];

const RISK_STYLE = {
  LOW: { text: "text-emerald-300", bg: "bg-emerald-400", chip: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300" },
  MEDIUM: { text: "text-amber-300", bg: "bg-amber-300", chip: "border-amber-400/40 bg-amber-400/10 text-amber-300" },
  HIGH: { text: "text-orange-300", bg: "bg-orange-400", chip: "border-orange-400/40 bg-orange-400/10 text-orange-300" },
  CRITICAL: { text: "text-red-300", bg: "bg-red-400", chip: "border-red-400/40 bg-red-400/10 text-red-300" },
  UNKNOWN: { text: "text-slate-300", bg: "bg-slate-500", chip: "border-slate-600 bg-slate-800 text-slate-300" },
};

const STEP_LABELS = {
  validate_request: "Check the request",
  get_research: "Get weather evidence",
  resolve_flights: "Choose flights to analyse",
  assess_weather: "Run weather rules",
  analyse_flights: "Score and rank flights",
  write_summary: "Write the summary",
  finalize: "Assemble the result",
};

const STATUS_LABELS = {
  success: "Completed",
  partial_success: "Completed with gaps",
  no_data: "Nothing to analyse",
  failed: "Failed",
};

function riskStyle(level) {
  return RISK_STYLE[String(level || "UNKNOWN").toUpperCase()] || RISK_STYLE.UNKNOWN;
}

// ------------------------------------------------------------
// Small pieces
// ------------------------------------------------------------

function RiskBadge({ level }) {
  const style = riskStyle(level);
  return (
    <span className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold ${style.chip}`}>
      {level || "Unknown"}
    </span>
  );
}

// A bar from 0 to 100 with tick marks where the risk levels change (25 / 50 / 75).
function ScoreRail({ score, level }) {
  const style = riskStyle(level);
  return (
    <div
      className="relative h-2.5 w-full rounded-full bg-slate-800"
      role="img"
      aria-label={`Combined risk score ${score} out of 100`}
    >
      <div
        className={`h-full rounded-full ${style.bg}`}
        style={{ width: `${Math.max(2, Math.min(100, score))}%` }}
      />
      {[25, 50, 75].map((tick) => (
        <span
          key={tick}
          className="absolute top-[-3px] h-[16px] w-px bg-slate-600"
          style={{ left: `${tick}%` }}
        />
      ))}
    </div>
  );
}

function Card({ title, hint, children, className = "" }) {
  return (
    <section className={`rounded-xl border border-slate-800 bg-slate-900 p-5 ${className}`}>
      {title && (
        <div className="mb-4">
          <h2 className="text-lg font-semibold text-white">{title}</h2>
          {hint && <p className="mt-1 text-sm text-slate-400">{hint}</p>}
        </div>
      )}
      {children}
    </section>
  );
}

const inputClass =
  "w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-sky-400 focus:outline-none focus:ring-2 focus:ring-sky-400/30";

// ------------------------------------------------------------
// Build the request
// ------------------------------------------------------------

function newId() {
  if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
  return `ui-${Date.now()}`;
}

function buildResearch(airport, scenarioKey) {
  const scenario = SCENARIOS[scenarioKey];
  return {
    request_id: newId(),
    workflow_id: `UI-${scenarioKey.toUpperCase()}`,
    status: "success",
    airport_code: airport,
    data_mode: "synthetic",
    summary: `${scenario.label}: synthetic what-if weather, not a real observation.`,
    weather: {
      status: "success",
      provider: "demo-scenario",
      data_type: "synthetic",
      observations: scenario.observations,
    },
  };
}

// ------------------------------------------------------------
// Page
// ------------------------------------------------------------

export default function AnalysisAgent() {
  const [airport, setAirport] = useState("DEL");
  const [weatherSource, setWeatherSource] = useState("storm");
  const [flightSource, setFlightSource] = useState("typed");
  const [flights, setFlights] = useState(SAMPLE_FLIGHTS);
  const [description, setDescription] = useState("Thunderstorm approaching the airport");

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);

  function updateFlight(index, field, value) {
    setFlights((rows) =>
      rows.map((row, i) => (i === index ? { ...row, [field]: value } : row))
    );
  }

  async function runAnalysis() {
    setError("");
    const code = airport.trim().toUpperCase();

    if (!/^[A-Z]{3,4}$/.test(code)) {
      setError("Enter a 3 or 4 letter airport code, for example DEL.");
      return;
    }

    let payloadFlights = [];
    if (flightSource === "typed") {
      payloadFlights = flights
        .filter((f) => f.flight_number.trim())
        .map((f) => ({
          flight_number: f.flight_number.trim(),
          status: f.status,
          delay_minutes: Math.max(0, Number.parseInt(f.delay_minutes, 10) || 0),
        }));
      if (payloadFlights.length === 0) {
        setError("Add at least one flight, or switch to database flights.");
        return;
      }
      if (payloadFlights.some((f) => f.flight_number.length < 2)) {
        setError("Each flight number needs at least 2 characters.");
        return;
      }
    }

    const body = {
      airport_code: code,
      disruption_description: description,
      flights: payloadFlights,
      affected_flights: [],
    };

    if (weatherSource === "live") {
      body.data_mode = "live";
    } else {
      body.research_result = buildResearch(code, weatherSource);
      body.data_mode = "synthetic";
    }

    setLoading(true);
    setResult(null);

    try {
      const response = await api.post("/api/analysis/execute", body);
      setResult(response.data);
    } catch (err) {
      if (!err.response) {
        setError("Cannot reach the backend. Check that uvicorn is running on port 8000.");
      } else if (err.response.status === 401) {
        setError("Your session has expired. Sign in again.");
      } else {
        const detail = err.response.data?.detail;
        setError(
          typeof detail === "string"
            ? detail
            : "The analysis request was rejected. Check the airport code and flights."
        );
      }
    } finally {
      setLoading(false);
    }
  }

  const chartData = (result?.flight_analyses || []).map((f) => ({
    flight: f.flight_number,
    "Reported delay": f.reported_delay_minutes,
    "Estimated delay": f.delay_estimate.expected_delay_minutes,
  }));

  return (
    <div className="space-y-6">
      <div>
        <p className="text-sm font-medium text-sky-400">AI Operations</p>
        <h1 className="mt-2 text-3xl font-bold text-white">Analysis Agent</h1>
        <p className="mt-2 max-w-3xl text-sm text-slate-400">
          Turns weather and flight information into estimated risk, then ranks
          flights by how soon they need attention. It does not make decisions.
        </p>
      </div>

      <div className="rounded-lg border border-amber-400/30 bg-amber-400/10 px-4 py-3 text-sm text-amber-200">
        Advisory only. Every delay value on this page is an estimate from
        simulated rules, not an official forecast or an ATC clearance.
      </div>

      {/* ---------------- INPUT ---------------- */}
      <Card
        title="Set up an analysis"
        hint="Pick the weather and the flights, then run the agent."
      >
        <div className="grid gap-5 lg:grid-cols-3">
          <div>
            <label htmlFor="airport" className="mb-1.5 block text-sm font-medium text-slate-300">
              Airport code
            </label>
            <input
              id="airport"
              className={inputClass}
              value={airport}
              maxLength={4}
              onChange={(e) => setAirport(e.target.value.toUpperCase())}
              placeholder="DEL"
            />

            <label htmlFor="description" className="mb-1.5 mt-4 block text-sm font-medium text-slate-300">
              What is happening?
            </label>
            <input
              id="description"
              className={inputClass}
              value={description}
              maxLength={200}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Short description of the disruption"
            />
          </div>

          <fieldset>
            <legend className="mb-1.5 text-sm font-medium text-slate-300">Weather</legend>
            <div className="space-y-2">
              {[
                ["storm", SCENARIOS.storm.label, SCENARIOS.storm.note],
                ["calm", SCENARIOS.calm.label, SCENARIOS.calm.note],
                ["live", "Live weather (Open-Meteo)", "Fetched now for the airport. Needs internet."],
              ].map(([key, label, note]) => (
                <label
                  key={key}
                  className={`flex cursor-pointer gap-3 rounded-lg border p-3 text-sm ${
                    weatherSource === key
                      ? "border-sky-400 bg-sky-400/10"
                      : "border-slate-700 hover:border-slate-500"
                  }`}
                >
                  <input
                    type="radio"
                    name="weather"
                    className="mt-1 accent-sky-400"
                    checked={weatherSource === key}
                    onChange={() => setWeatherSource(key)}
                  />
                  <span>
                    <span className="block font-medium text-white">{label}</span>
                    <span className="text-xs text-slate-400">{note}</span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>

          <fieldset>
            <legend className="mb-1.5 text-sm font-medium text-slate-300">Flights</legend>
            <div className="space-y-2">
              {[
                ["typed", "Flights I enter below", "Edit the table to try different cases."],
                ["database", "Flights from the database", "Uses flights saved for this airport."],
              ].map(([key, label, note]) => (
                <label
                  key={key}
                  className={`flex cursor-pointer gap-3 rounded-lg border p-3 text-sm ${
                    flightSource === key
                      ? "border-sky-400 bg-sky-400/10"
                      : "border-slate-700 hover:border-slate-500"
                  }`}
                >
                  <input
                    type="radio"
                    name="flights"
                    className="mt-1 accent-sky-400"
                    checked={flightSource === key}
                    onChange={() => setFlightSource(key)}
                  />
                  <span>
                    <span className="block font-medium text-white">{label}</span>
                    <span className="text-xs text-slate-400">{note}</span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
        </div>

        {flightSource === "typed" && (
          <div className="mt-5 overflow-x-auto">
            <table className="w-full min-w-[560px] text-left text-sm">
              <thead className="text-slate-400">
                <tr>
                  <th className="pb-2 pr-3 font-medium">Flight number</th>
                  <th className="pb-2 pr-3 font-medium">Status</th>
                  <th className="pb-2 pr-3 font-medium">Delay so far (minutes)</th>
                  <th className="pb-2" />
                </tr>
              </thead>
              <tbody>
                {flights.map((flight, index) => (
                  <tr key={index} className="border-t border-slate-800">
                    <td className="py-2 pr-3">
                      <input
                        aria-label={`Flight number, row ${index + 1}`}
                        className={inputClass}
                        value={flight.flight_number}
                        onChange={(e) => updateFlight(index, "flight_number", e.target.value.toUpperCase())}
                      />
                    </td>
                    <td className="py-2 pr-3">
                      <select
                        aria-label={`Status, row ${index + 1}`}
                        className={inputClass}
                        value={flight.status}
                        onChange={(e) => updateFlight(index, "status", e.target.value)}
                      >
                        {STATUSES.map((s) => (
                          <option key={s} value={s}>{s}</option>
                        ))}
                      </select>
                    </td>
                    <td className="py-2 pr-3">
                      <input
                        aria-label={`Delay minutes, row ${index + 1}`}
                        type="number"
                        min="0"
                        className={inputClass}
                        value={flight.delay_minutes}
                        onChange={(e) => updateFlight(index, "delay_minutes", e.target.value)}
                      />
                    </td>
                    <td className="py-2 text-right">
                      <button
                        type="button"
                        onClick={() => setFlights((rows) => rows.filter((_, i) => i !== index))}
                        className="rounded-md px-2 py-1 text-xs text-slate-400 hover:bg-slate-800 hover:text-red-300"
                      >
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <button
              type="button"
              disabled={flights.length >= 20}
              onClick={() =>
                setFlights((rows) => [...rows, { flight_number: "", status: "SCHEDULED", delay_minutes: 0 }])
              }
              className="mt-3 rounded-lg border border-slate-700 px-3 py-1.5 text-sm text-slate-200 hover:border-sky-400 hover:text-sky-300 disabled:opacity-40"
            >
              Add a flight
            </button>
          </div>
        )}

        <div className="mt-6 flex flex-wrap items-center gap-4">
          <button
            type="button"
            onClick={runAnalysis}
            disabled={loading}
            className="rounded-lg bg-sky-400 px-5 py-2.5 text-sm font-semibold text-slate-950 hover:bg-sky-300 focus:outline-none focus:ring-2 focus:ring-sky-300/50 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {loading ? "Running analysis…" : "Run analysis"}
          </button>
          {loading && (
            <p className="text-sm text-slate-400" aria-live="polite">
              Getting weather and scoring flights. Live weather can take a few seconds.
            </p>
          )}
          {error && (
            <p className="text-sm text-red-300" role="alert">
              {error}
            </p>
          )}
        </div>
      </Card>

      {/* ---------------- RESULT ---------------- */}
      {result && (
        <div className="space-y-6" aria-live="polite">
          <Card>
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-full border border-slate-600 bg-slate-800 px-2.5 py-0.5 text-xs font-medium text-slate-200">
                {STATUS_LABELS[result.status] || result.status}
              </span>
              <span className="rounded-full border border-slate-600 bg-slate-800 px-2.5 py-0.5 text-xs text-slate-300">
                {result.data_mode === "synthetic" ? "Synthetic data" : "Live data"}
              </span>
              <span className="rounded-full border border-slate-600 bg-slate-800 px-2.5 py-0.5 text-xs text-slate-300">
                {result.summary_source === "llm" ? "Summary written by AI and checked" : "Template summary"}
              </span>
            </div>
            <p className="mt-4 max-w-4xl text-base leading-relaxed text-slate-100">{result.summary}</p>
          </Card>

          <div className="grid gap-6 lg:grid-cols-3">
            <Card title={`Weather at ${result.airport_code}`} className="lg:col-span-1">
              <div className="flex items-center gap-3">
                <RiskBadge level={result.airport_risk_level} />
                <span className="text-sm text-slate-400">estimated weather risk</span>
              </div>

              {result.weather_assessment?.status === "evaluated" ? (
                <>
                  <ul className="mt-4 space-y-1.5 text-sm text-slate-200">
                    {result.weather_assessment.messages.map((m) => (
                      <li key={m}>{m}</li>
                    ))}
                  </ul>
                  <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-slate-800 pt-4 text-sm">
                    {[
                      ["Wind", result.weather_assessment.inputs_used.wind_speed_kmh, "km/h"],
                      ["Gusts", result.weather_assessment.inputs_used.wind_gust_kmh, "km/h"],
                      ["Visibility", result.weather_assessment.inputs_used.visibility_m, "m"],
                      ["Rain", result.weather_assessment.inputs_used.rainfall_mm, "mm"],
                    ].map(([label, value, unit]) => (
                      <div key={label}>
                        <dt className="text-slate-500">{label}</dt>
                        <dd className="text-white">{value ?? "n/a"} {value != null ? unit : ""}</dd>
                      </div>
                    ))}
                  </dl>
                  <p className="mt-4 text-xs text-slate-500">
                    Source: {result.weather_assessment.weather_source}
                  </p>
                </>
              ) : (
                <p className="mt-4 text-sm text-slate-400">
                  Weather evidence was not available, so only flight status and delays were used.
                </p>
              )}
            </Card>

            <Card
              title="Flights by priority"
              hint="Highest estimated risk first. The bar shows the combined score from 0 to 100."
              className="lg:col-span-2"
            >
              <div className="mb-4 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-400">
                {[
                  ["LOW", "0–24"],
                  ["MEDIUM", "25–49"],
                  ["HIGH", "50–74"],
                  ["CRITICAL", "75+"],
                ].map(([level, range]) => (
                  <span key={level} className="flex items-center gap-1.5">
                    <span className={`h-2 w-2 rounded-full ${riskStyle(level).bg}`} />
                    {level.charAt(0) + level.slice(1).toLowerCase()} {range}
                  </span>
                ))}
              </div>

              {result.flight_analyses.length === 0 ? (
                <p className="text-sm text-slate-400">
                  No flights were analysed. Add flights above or save flights for this airport first.
                </p>
              ) : (
                <ol className="space-y-3">
                  {result.flight_analyses.map((f) => (
                    <li key={f.flight_number} className="rounded-lg border border-slate-800 bg-slate-950/60 p-4">
                      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                        <span className="flex h-7 w-7 items-center justify-center rounded-full bg-slate-800 text-sm font-semibold text-white">
                          {f.priority_rank}
                        </span>
                        <span className="text-lg font-semibold text-white">{f.flight_number}</span>
                        <span className="text-sm text-slate-400">{f.status}</span>
                        <RiskBadge level={f.overall_risk_level} />
                        <span className="ml-auto text-right text-sm">
                          <span className={`font-semibold ${riskStyle(f.overall_risk_level).text}`}>
                            about {f.delay_estimate.expected_delay_minutes} min
                          </span>
                          <span className="text-slate-400">
                            {" "}estimated delay, {Math.round(f.delay_estimate.delay_probability * 100)}% estimated chance
                          </span>
                        </span>
                      </div>

                      <div className="mt-3 flex items-center gap-3">
                        <div className="flex-1"><ScoreRail score={f.combined_score} level={f.overall_risk_level} /></div>
                        <span className="w-10 text-right text-sm tabular-nums text-slate-300">{f.combined_score}</span>
                      </div>

                      {f.delay_estimate.top_factors.length > 0 && (
                        <ul className="mt-3 flex flex-wrap gap-2">
                          {f.delay_estimate.top_factors.map((factor) => (
                            <li
                              key={factor.factor}
                              title={factor.value}
                              className="rounded-md bg-slate-800 px-2 py-1 text-xs text-slate-300"
                            >
                              {factor.factor.replaceAll("_", " ")} +{factor.impact}
                            </li>
                          ))}
                        </ul>
                      )}
                    </li>
                  ))}
                </ol>
              )}
            </Card>
          </div>

          {chartData.length > 0 && (
            <Card title="Reported and estimated delay" hint="Minutes, by flight. Estimated values are not guaranteed.">
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chartData} margin={{ top: 5, right: 10, left: 0, bottom: 5 }}>
                    <CartesianGrid stroke="#1e293b" vertical={false} />
                    <XAxis dataKey="flight" stroke="#94a3b8" tick={{ fontSize: 12 }} />
                    <YAxis stroke="#94a3b8" tick={{ fontSize: 12 }} unit=" min" width={64} />
                    <Tooltip
                      contentStyle={{ background: "#0f172a", border: "1px solid #334155", borderRadius: 8 }}
                      labelStyle={{ color: "#e2e8f0" }}
                      cursor={{ fill: "#1e293b66" }}
                    />
                    <Legend wrapperStyle={{ fontSize: 12 }} />
                    <Bar dataKey="Reported delay" fill="#64748b" radius={[4, 4, 0, 0]} />
                    <Bar dataKey="Estimated delay" fill="#38bdf8" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Card>
          )}

          <div className="grid gap-6 lg:grid-cols-2">
            <Card title="What the agent did" hint="Each step is recorded so you can see how the result was produced.">
              <ol className="space-y-3">
                {result.activity.map((step, index) => {
                  const dot =
                    step.status === "completed"
                      ? "bg-emerald-400"
                      : step.status === "failed"
                      ? "bg-red-400"
                      : "bg-slate-500";
                  return (
                    <li key={`${step.step}-${index}`} className="flex gap-3">
                      <span className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${dot}`} />
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-white">
                          {STEP_LABELS[step.step] || step.step}
                          <span className="ml-2 text-xs font-normal text-slate-500">{step.status}</span>
                        </p>
                        <p className="text-sm text-slate-400">{step.detail}</p>
                      </div>
                    </li>
                  );
                })}
              </ol>
            </Card>

            <Card title="Limits of this analysis">
              <ul className="list-disc space-y-2 pl-5 text-sm text-slate-300">
                {result.limitations.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
              {result.missing_information.length > 0 && (
                <div className="mt-4 border-t border-slate-800 pt-4">
                  <p className="text-sm font-medium text-amber-200">Missing information</p>
                  <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-300">
                    {result.missing_information.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}
              {result.errors.length > 0 && (
                <div className="mt-4 border-t border-slate-800 pt-4">
                  <p className="text-sm font-medium text-red-300">Problems during the run</p>
                  <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-300">
                    {result.errors.map((e, i) => (
                      <li key={`${e.code}-${i}`}>{e.message}</li>
                    ))}
                  </ul>
                </div>
              )}
            </Card>
          </div>

          <p className="text-xs text-slate-500">{result.disclaimer}</p>
        </div>
      )}
    </div>
  );
}
