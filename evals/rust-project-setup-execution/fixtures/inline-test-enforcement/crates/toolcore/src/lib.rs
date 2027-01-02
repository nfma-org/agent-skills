//! Core decisions for the tool server.

/// Maximum number of questions accepted in one request.
pub const MAX_QUESTIONS: usize = 64;

/// Error returned when a request exceeds [`MAX_QUESTIONS`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TooManyQuestions {
    /// Number of questions received.
    pub received: usize,
}

impl core::fmt::Display for TooManyQuestions {
    fn fmt(&self, formatter: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        write!(formatter, "{} questions exceed the limit of {MAX_QUESTIONS}", self.received)
    }
}

impl std::error::Error for TooManyQuestions {}

/// Admits a request with `count` questions.
///
/// # Errors
///
/// Returns [`TooManyQuestions`] when `count` exceeds [`MAX_QUESTIONS`].
pub const fn admit(count: usize) -> Result<usize, TooManyQuestions> {
    if count > MAX_QUESTIONS {
        Err(TooManyQuestions { received: count })
    } else {
        Ok(count)
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn admits_zero() {
        assert_eq!(super::admit(0), Ok(0), "zero questions fit");
    }
}
