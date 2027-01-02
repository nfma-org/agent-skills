//! Outbound adapter for the rates vendor HTTP API.

use std::time::Duration;

use ratebook_domain::{ApiKey, BaseUrl, Currency, Rate, TimeoutSeconds};
use ratebook_ports::{RateLookup, RateLookupError};
use reqwest::{StatusCode, header};

/// Response DTO from `GET /v1/rate`.
#[derive(Debug, serde::Deserialize)]
pub struct RateResponseDto {
    pub from: String,
    pub to: String,
    pub rate: f64,
}

impl RateResponseDto {
    /// Reject a mismatched currency pair before constructing a domain rate.
    pub fn into_rate(self, from: Currency, to: Currency) -> Result<Rate, RateLookupError> {
        if self.from != from.as_str() || self.to != to.as_str() {
            return Err(RateLookupError::Unexpected("rate response does not match the request".into()));
        }
        Rate::new(self.rate).map_err(|error| RateLookupError::Unexpected(Box::new(error)))
    }
}

/// Retry policy for rate limiting and temporary unavailability.
#[derive(Debug, Clone, Copy)]
pub struct RetryPolicy {
    pub max_attempts: u8,
    pub base_delay: Duration,
}

impl RetryPolicy {
    pub fn backoff(self, attempt: u8, retry_after: Option<Duration>) -> Duration {
        retry_after.unwrap_or_else(|| self.base_delay.saturating_mul(1_u32 << attempt.min(6)))
    }
}

pub struct VendorHttpRates {
    client: reqwest::Client,
    base_url: BaseUrl,
    authorization: header::HeaderValue,
    retry: RetryPolicy,
}

impl VendorHttpRates {
    pub fn new(base_url: BaseUrl, timeout: TimeoutSeconds, key: &ApiKey, retry: RetryPolicy) -> Result<Self, RateLookupError> {
        let client = reqwest::Client::builder()
            .timeout(Duration::from_secs(u64::from(timeout.value())))
            .build()
            .map_err(|error| RateLookupError::Unexpected(Box::new(error)))?;
        let mut authorization = header::HeaderValue::from_str(&format!("Bearer {}", key.expose()))
            .map_err(|error| RateLookupError::Unexpected(Box::new(error)))?;
        authorization.set_sensitive(true);
        Ok(Self { client, base_url, authorization, retry })
    }

    async fn attempt(&self, from: Currency, to: Currency) -> Result<reqwest::Response, reqwest::Error> {
        self.client
            .get(format!("{}/v1/rate", self.base_url.as_str()))
            .query(&[("from", from.as_str()), ("to", to.as_str())])
            .header(header::AUTHORIZATION, self.authorization.clone())
            .send()
            .await
    }
}

fn retry_after(response: &reqwest::Response) -> Option<Duration> {
    response
        .headers()
        .get(header::RETRY_AFTER)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.parse().ok())
        .map(Duration::from_secs)
}

impl RateLookup for VendorHttpRates {
    async fn rate(&self, from: Currency, to: Currency) -> Result<Rate, RateLookupError> {
        let mut attempt = 0_u8;
        loop {
            attempt = attempt.saturating_add(1);
            let response = self.attempt(from, to).await.map_err(|error| RateLookupError::Unexpected(Box::new(error)))?;
            match response.status() {
                StatusCode::OK => {
                    let dto: RateResponseDto =
                        response.json().await.map_err(|error| RateLookupError::Unexpected(Box::new(error)))?;
                    return dto.into_rate(from, to);
                }
                StatusCode::TOO_MANY_REQUESTS | StatusCode::SERVICE_UNAVAILABLE if attempt < self.retry.max_attempts => {
                    tokio::time::sleep(self.retry.backoff(attempt, retry_after(&response))).await;
                }
                StatusCode::TOO_MANY_REQUESTS | StatusCode::SERVICE_UNAVAILABLE => return Err(RateLookupError::Unavailable),
                StatusCode::UNAUTHORIZED => return Err(RateLookupError::Unauthorized),
                StatusCode::NOT_FOUND => return Err(RateLookupError::PairUnavailable),
                status => return Err(RateLookupError::Unexpected(format!("unexpected status {status}").into())),
            }
        }
    }
}
