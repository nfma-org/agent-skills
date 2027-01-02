//! Command-line inbound adapter: `convert <amount> <from> <to>`.

use ratebook_domain::{Amount, Conversion, ConversionRequest, Currency, InvalidValue};
use ratebook_service::{ConversionError, Converting};

/// Inbound DTO: the raw command line, checked for shape only.
#[derive(Debug, PartialEq, Eq)]
pub struct ConvertArgsDto {
    pub amount: String,
    pub from: String,
    pub to: String,
}

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum UsageError {
    #[error("usage: ratebook convert <amount> <from> <to>")]
    Shape,
    #[error("amount is not a number")]
    AmountNotNumeric,
    #[error("{0}")]
    Invalid(#[from] InvalidValue),
}

impl ConvertArgsDto {
    pub fn parse<I: IntoIterator<Item = String>>(args: I) -> Result<Self, UsageError> {
        let mut args = args.into_iter();
        match (args.next().as_deref(), args.next(), args.next(), args.next(), args.next()) {
            (Some("convert"), Some(amount), Some(from), Some(to), None) if from.len() == 3 && to.len() == 3 => {
                Ok(Self { amount, from, to })
            }
            _ => Err(UsageError::Shape),
        }
    }
}

impl TryFrom<ConvertArgsDto> for ConversionRequest {
    type Error = UsageError;

    fn try_from(dto: ConvertArgsDto) -> Result<Self, Self::Error> {
        let value: f64 = dto.amount.parse().map_err(|_| UsageError::AmountNotNumeric)?;
        Ok(Self {
            amount: Amount::new(value)?,
            from: Currency::new(&dto.from.to_ascii_uppercase())?,
            to: Currency::new(&dto.to.to_ascii_uppercase())?,
        })
    }
}

/// Response DTO: one line of output.
pub fn render(conversion: &Conversion) -> String {
    format!(
        "{:.2} {} = {:.2} {}",
        conversion.request.amount.value(),
        conversion.request.from,
        conversion.converted.value(),
        conversion.request.to
    )
}

fn public_message(error: &ConversionError) -> String {
    match error {
        ConversionError::UnsupportedCurrency(currency) => format!("{currency} is not supported"),
        ConversionError::RateLookup(_) => "the exchange rate could not be fetched".to_owned(),
        ConversionError::OutOfRange(_) => "the converted amount is out of range".to_owned(),
    }
}

/// Runs one command; returns the text to print and whether it succeeded.
pub async fn run<S: Converting, I: IntoIterator<Item = String>>(service: &S, args: I) -> Result<String, String> {
    let request = ConvertArgsDto::parse(args)
        .and_then(ConversionRequest::try_from)
        .map_err(|error| error.to_string())?;
    service.convert(request).await.map(|conversion| render(&conversion)).map_err(|error| public_message(&error))
}
