use std::time::Duration;
use ratebook_domain::{ConversionRequest, Rate};

pub enum LookupError { RateLimited, Other }

pub trait RateLookup {
    fn rate(&self, from: &str, to: &str) -> impl std::future::Future<Output = Result<Rate, LookupError>> + Send;
}

pub struct App<R> { pub rates: R, pub supported: Vec<String> }

impl<R: RateLookup> App<R> {
    pub async fn convert(&self, request: ConversionRequest) -> Result<f64, String> {
        let mut attempt = 0;
        loop {
            attempt += 1;
            match self.rates.rate(&request.from, &request.to).await {
                Ok(rate) => return Ok(request.amount * rate.rate),
                Err(LookupError::RateLimited) if attempt < 4 => tokio::time::sleep(Duration::from_millis(250 << attempt)).await,
                Err(_) => return Err("rate unavailable".into()),
            }
        }
    }
}
