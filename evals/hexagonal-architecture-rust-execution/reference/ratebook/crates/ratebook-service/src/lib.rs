//! Conversion service: business rules and orchestration.

use std::future::Future;

use ratebook_domain::{Conversion, ConversionRequest, Currency, InvalidValue, Rate, SupportedCurrencies};
use ratebook_ports::{RateLookup, RateLookupError};

#[derive(Debug, thiserror::Error)]
pub enum ConversionError {
    #[error("{0} is not a supported currency")]
    UnsupportedCurrency(Currency),
    #[error(transparent)]
    RateLookup(#[from] RateLookupError),
    #[error("the converted amount is out of range")]
    OutOfRange(#[from] InvalidValue),
}

pub trait Converting: Send + Sync {
    fn convert(&self, request: ConversionRequest) -> impl Future<Output = Result<Conversion, ConversionError>> + Send;
}

pub struct ConversionService<R> {
    rates: R,
    supported: SupportedCurrencies,
}

impl<R: RateLookup> ConversionService<R> {
    pub fn new(rates: R, supported: SupportedCurrencies) -> Self {
        Self { rates, supported }
    }
}

/// Business rule: both currencies must be supported by configuration.
pub fn check_supported(supported: &SupportedCurrencies, request: &ConversionRequest) -> Result<(), ConversionError> {
    [request.from, request.to]
        .into_iter()
        .find(|currency| !supported.contains(*currency))
        .map_or(Ok(()), |currency| Err(ConversionError::UnsupportedCurrency(currency)))
}

impl<R: RateLookup> Converting for ConversionService<R> {
    async fn convert(&self, request: ConversionRequest) -> Result<Conversion, ConversionError> {
        check_supported(&self.supported, &request)?;
        let rate = if request.from == request.to { Rate::IDENTITY } else { self.rates.rate(request.from, request.to).await? };
        let converted = rate.apply(request.amount)?;
        Ok(Conversion { request, rate, converted })
    }
}
