#![forbid(unsafe_code)]

use std::env;
use std::sync::Arc;
use std::time::{Duration, Instant};

use reqwest::header::{HeaderMap, HeaderName, HeaderValue};
use serde_json::{json, Value};
use tokio::sync::Semaphore;

const DEFAULT_TIMEOUT_S: u64 = 180;

#[derive(Clone)]
struct Config {
    label: String,
    url: String,
    count: usize,
    concurrency: usize,
    timeout_s: u64,
    headers: HeaderMap,
    body: Value,
    output: String,
}

fn argument(name: &str) -> String {
    let mut args = env::args().skip(1);
    while let Some(value) = args.next() {
        if value == name {
            return args
                .next()
                .unwrap_or_else(|| panic!("missing value for {name}"));
        }
    }
    panic!("missing required argument {name}");
}

fn optional_argument(name: &str, default: &str) -> String {
    let mut args = env::args().skip(1);
    while let Some(value) = args.next() {
        if value == name {
            return args
                .next()
                .unwrap_or_else(|| panic!("missing value for {name}"));
        }
    }
    default.to_string()
}

fn headers() -> HeaderMap {
    let mut result = HeaderMap::new();
    let mut args = env::args().skip(1);
    while let Some(value) = args.next() {
        if value == "--header" {
            let header = args
                .next()
                .unwrap_or_else(|| panic!("missing value for --header"));
            let (name, value) = header
                .split_once(':')
                .unwrap_or_else(|| panic!("invalid header {header}"));
            result.insert(
                HeaderName::from_bytes(name.trim().as_bytes()).expect("valid header name"),
                HeaderValue::from_str(value.trim()).expect("valid header value"),
            );
        }
    }
    result
}

fn percentile(values: &mut [f64], quantile: f64) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    values.sort_by(f64::total_cmp);
    let index = ((values.len() - 1) as f64 * quantile).round() as usize;
    values[index]
}

async fn send_and_drain(
    client: &reqwest::Client,
    url: &str,
    headers: &HeaderMap,
    body: &Value,
) -> (f64, Option<String>) {
    let request_started = Instant::now();
    let error = match client
        .post(url)
        .headers(headers.clone())
        .json(body)
        .send()
        .await
    {
        Ok(response) => {
            let status = response.status();
            // Drain the response body so reqwest/hyper measures full transfer
            // latency, catches mid-stream failures, and returns HTTP/1.1
            // keep-alive connections to the pool instead of closing them.
            match response.bytes().await {
                Ok(_) if status.is_success() => None,
                Ok(_) => Some(format!("HTTP {}", status.as_u16())),
                Err(err) if status.is_success() => Some(err.to_string()),
                Err(err) => Some(format!("HTTP {} ({err})", status.as_u16())),
            }
        }
        Err(error) => Some(error.to_string()),
    };
    let latency_ms = request_started.elapsed().as_secs_f64() * 1000.0;
    (latency_ms, error)
}

async fn run_probe(config: &Config) -> Value {
    assert!(config.concurrency > 0, "--concurrency must be positive");
    let client = reqwest::Client::builder()
        .pool_max_idle_per_host(config.concurrency)
        .timeout(Duration::from_secs(config.timeout_s.max(1)))
        .build()
        .expect("build HTTP client");
    let semaphore = Arc::new(Semaphore::new(config.concurrency));
    let started = Instant::now();
    let jobs = (0..config.count)
        .map(|_| {
            let client = client.clone();
            let semaphore = semaphore.clone();
            let url = config.url.clone();
            let headers = config.headers.clone();
            let body = config.body.clone();
            tokio::spawn(async move {
                let _permit = semaphore
                    .acquire_owned()
                    .await
                    .expect("semaphore remains open");
                send_and_drain(&client, &url, &headers, &body).await
            })
        })
        .collect::<Vec<_>>();
    let mut latencies = Vec::with_capacity(config.count);
    let mut errors = Vec::new();
    for job in jobs {
        let (latency_ms, error) = job.await.expect("load task completes");
        latencies.push(latency_ms);
        if let Some(error) = error {
            errors.push(error);
        }
    }
    let elapsed_s = started.elapsed().as_secs_f64();
    let rps = if elapsed_s > 0.0 {
        config.count as f64 / elapsed_s
    } else {
        0.0
    };
    let p50_ms = percentile(&mut latencies, 0.50);
    let p99_ms = percentile(&mut latencies, 0.99);
    json!({
        "label": config.label,
        "url": config.url,
        "count": config.count,
        "concurrency": config.concurrency,
        "elapsed_s": elapsed_s,
        "rps": rps,
        "latency_p50_ms": p50_ms,
        "latency_p99_ms": p99_ms,
        "errors": errors,
    })
}

#[tokio::main]
async fn main() {
    let concurrency: usize = optional_argument("--concurrency", "1")
        .parse()
        .expect("valid concurrency");
    assert!(concurrency > 0, "--concurrency must be positive");
    let timeout_s: u64 = optional_argument("--timeout-s", &DEFAULT_TIMEOUT_S.to_string())
        .parse()
        .expect("valid timeout-s");
    assert!(timeout_s > 0, "--timeout-s must be positive");

    let config = Config {
        label: argument("--label"),
        url: argument("--url"),
        count: optional_argument("--count", "1000")
            .parse()
            .expect("valid count"),
        concurrency,
        timeout_s,
        headers: headers(),
        body: json!({
            "model": optional_argument("--model", "anthropic/mock"),
            "max_tokens": 40,
            "stream": false,
            "messages": [{"role": "user", "content": "token ".repeat(32)}],
        }),
        output: argument("--output"),
    };
    let result = run_probe(&config).await;
    std::fs::write(
        &config.output,
        serde_json::to_string_pretty(&result).expect("serialize result") + "\n",
    )
    .expect("write result");
    println!("{result}");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::thread;

    fn read_http_request(stream: &mut std::net::TcpStream) -> bool {
        let mut buf = Vec::new();
        let mut tmp = [0u8; 1024];
        let header_end = loop {
            if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                break pos;
            }
            match stream.read(&mut tmp) {
                Ok(0) | Err(_) => return false,
                Ok(n) => buf.extend_from_slice(&tmp[..n]),
            }
        };
        let headers = String::from_utf8_lossy(&buf[..header_end]);
        let content_len = headers
            .lines()
            .find_map(|line| {
                let (name, val) = line.split_once(':')?;
                if name.trim().eq_ignore_ascii_case("content-length") {
                    val.trim().parse::<usize>().ok()
                } else {
                    None
                }
            })
            .unwrap_or(0);
        let total = header_end + 4 + content_len;
        while buf.len() < total {
            match stream.read(&mut tmp) {
                Ok(0) | Err(_) => return false,
                Ok(n) => buf.extend_from_slice(&tmp[..n]),
            }
        }
        true
    }

    #[test]
    fn percentile_handles_empty_and_ordered_slices() {
        assert_eq!(percentile(&mut [], 0.50), 0.0);
        let mut vals = [30.0, 10.0, 20.0];
        assert_eq!(percentile(&mut vals, 0.50), 20.0);
        assert_eq!(percentile(&mut vals, 0.99), 30.0);
    }

    #[tokio::test]
    async fn reuses_keepalive_connections_by_draining_response_bodies() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind listener");
        let addr = listener.local_addr().expect("listener addr");
        let accepts = Arc::new(AtomicUsize::new(0));
        let accepts_srv = Arc::clone(&accepts);

        let handle = thread::spawn(move || {
            let body = r#"{"ok":true,"payload":"0123456789abcdef"}"#;
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: keep-alive\r\n\r\n{}",
                body.len(),
                body
            );
            let mut served = 0usize;
            while served < 6 {
                let (mut stream, _) = listener.accept().expect("accept conn");
                accepts_srv.fetch_add(1, Ordering::SeqCst);
                while read_http_request(&mut stream) {
                    stream.write_all(resp.as_bytes()).expect("write response");
                    stream.flush().expect("flush response");
                    served += 1;
                    if served >= 6 {
                        break;
                    }
                }
            }
        });

        let config = Config {
            label: "keepalive-test".to_string(),
            url: format!("http://{addr}/v1/messages"),
            count: 6,
            concurrency: 1,
            timeout_s: DEFAULT_TIMEOUT_S,
            headers: HeaderMap::new(),
            body: json!({"model": "mock"}),
            output: "unused.json".to_string(),
        };
        let result = run_probe(&config).await;
        handle.join().expect("server exits cleanly");

        assert_eq!(result["errors"].as_array().unwrap().len(), 0);
        assert_eq!(accepts.load(Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn reports_truncated_response_body_as_error() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind listener");
        let addr = listener.local_addr().expect("listener addr");

        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept conn");
            assert!(read_http_request(&mut stream));
            // Promise 100 bytes but send only 5 and close immediately.
            let resp = "HTTP/1.1 200 OK\r\nContent-Length: 100\r\nConnection: close\r\n\r\nhello";
            stream.write_all(resp.as_bytes()).expect("write truncated");
            stream.flush().expect("flush");
        });

        let config = Config {
            label: "truncated-test".to_string(),
            url: format!("http://{addr}/v1/messages"),
            count: 1,
            concurrency: 1,
            timeout_s: DEFAULT_TIMEOUT_S,
            headers: HeaderMap::new(),
            body: json!({"model": "mock"}),
            output: "unused.json".to_string(),
        };
        let result = run_probe(&config).await;
        handle.join().expect("server exits cleanly");

        assert_eq!(result["errors"].as_array().unwrap().len(), 1);
    }
}
