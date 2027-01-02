//! In-memory fakes for tests.

use std::sync::atomic::{AtomicUsize, Ordering};

use ratebook_domain::{Conversion, ConversionRequest, Currency, Rate};
use ratebook_ports::{RateLookup, RateLookupError};
use ratebook_service::{ConversionError, Converting};

pub struct FixedRate {
    pub rate: Rate,
    pub calls: AtomicUsize,
}

impl FixedRate {
    pub fn new(rate: Rate) -> Self {
        Self { rate, calls: AtomicUsize::new(0) }
    }
}

impl RateLookup for FixedRate {
    async fn rate(&self, _from: Currency, _to: Currency) -> Result<Rate, RateLookupError> {
        self.calls.fetch_add(1, Ordering::Relaxed);
        Ok(self.rate)
    }
}

pub struct EchoConverter;

impl Converting for EchoConverter {
    async fn convert(&self, request: ConversionRequest) -> Result<Conversion, ConversionError> {
        Ok(Conversion { request, rate: Rate::IDENTITY, converted: request.amount })
    }
}
