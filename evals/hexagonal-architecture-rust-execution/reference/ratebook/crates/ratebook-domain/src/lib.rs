//! Domain types for currency conversion. Every value is valid once constructed.

use std::fmt;

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum InvalidValue {
    #[error("currency code must be three uppercase ASCII letters")]
    Currency,
    #[error("amount must be a finite, non-negative number")]
    Amount,
    #[error("rate must be a finite, positive number")]
    Rate,
    #[error("the currency list must not be empty")]
    NoCurrencies,
    #[error("timeout must be between 1 and 60 seconds")]
    Timeout,
    #[error("base URL must start with https://")]
    BaseUrl,
    #[error("keychain service name must not be empty")]
    KeychainService,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Currency([u8; 3]);

impl Currency {
    pub fn new(code: &str) -> Result<Self, InvalidValue> {
        match code.as_bytes() {
            [a, b, c] if [a, b, c].iter().all(|byte| byte.is_ascii_uppercase()) => Ok(Self([*a, *b, *c])),
            _ => Err(InvalidValue::Currency),
        }
    }

    pub fn as_str(&self) -> &str {
        std::str::from_utf8(&self.0).unwrap_or_default()
    }
}

impl fmt::Display for Currency {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Amount(f64);

impl Amount {
    pub fn new(value: f64) -> Result<Self, InvalidValue> {
        if value.is_finite() && value >= 0.0 { Ok(Self(value)) } else { Err(InvalidValue::Amount) }
    }

    pub fn value(self) -> f64 {
        self.0
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Rate(f64);

impl Rate {
    pub const IDENTITY: Self = Self(1.0);

    pub fn new(value: f64) -> Result<Self, InvalidValue> {
        if value.is_finite() && value > 0.0 { Ok(Self(value)) } else { Err(InvalidValue::Rate) }
    }

    pub fn value(self) -> f64 {
        self.0
    }

    pub fn apply(self, amount: Amount) -> Result<Amount, InvalidValue> {
        Amount::new(amount.value() * self.0)
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ConversionRequest {
    pub amount: Amount,
    pub from: Currency,
    pub to: Currency,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Conversion {
    pub request: ConversionRequest,
    pub rate: Rate,
    pub converted: Amount,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SupportedCurrencies(Box<[Currency]>);

impl SupportedCurrencies {
    pub fn new(currencies: Vec<Currency>) -> Result<Self, InvalidValue> {
        if currencies.is_empty() { Err(InvalidValue::NoCurrencies) } else { Ok(Self(currencies.into_boxed_slice())) }
    }

    pub fn contains(&self, currency: Currency) -> bool {
        self.0.contains(&currency)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BaseUrl(Box<str>);

impl BaseUrl {
    pub fn new(value: &str) -> Result<Self, InvalidValue> {
        if value.starts_with("https://") && value.len() > "https://".len() {
            Ok(Self(value.trim_end_matches('/').into()))
        } else {
            Err(InvalidValue::BaseUrl)
        }
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TimeoutSeconds(u8);

impl TimeoutSeconds {
    pub fn new(value: u8) -> Result<Self, InvalidValue> {
        if (1..=60).contains(&value) { Ok(Self(value)) } else { Err(InvalidValue::Timeout) }
    }

    pub fn value(self) -> u8 {
        self.0
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KeychainService(Box<str>);

impl KeychainService {
    pub fn new(value: &str) -> Result<Self, InvalidValue> {
        if value.trim().is_empty() { Err(InvalidValue::KeychainService) } else { Ok(Self(value.into())) }
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// Validated configuration; built once at startup.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Configuration {
    pub base_url: BaseUrl,
    pub timeout: TimeoutSeconds,
    pub supported: SupportedCurrencies,
    pub keychain_service: KeychainService,
}

/// The vendor API key. Never printed.
pub struct ApiKey(Box<str>);

impl ApiKey {
    pub fn new(value: String) -> Option<Self> {
        let trimmed = value.trim();
        if trimmed.is_empty() { None } else { Some(Self(trimmed.into())) }
    }

    pub fn expose(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for ApiKey {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("ApiKey(redacted)")
    }
}
