"""Provider contracts and adapters for AI Companion."""

from pda_providers.adapters import OnDeviceAdapter as OnDeviceAdapter
from pda_providers.embedding import EmbeddingAuthError as EmbeddingAuthError
from pda_providers.embedding import EmbeddingCapabilities as EmbeddingCapabilities
from pda_providers.embedding import (
    EmbeddingDimensionMismatchError as EmbeddingDimensionMismatchError,
)
from pda_providers.embedding import EmbeddingMetric as EmbeddingMetric
from pda_providers.embedding import EmbeddingProvider as EmbeddingProvider
from pda_providers.embedding import EmbeddingProviderError as EmbeddingProviderError
from pda_providers.embedding import EmbeddingQueueFullError as EmbeddingQueueFullError
from pda_providers.embedding import EmbeddingRateLimitError as EmbeddingRateLimitError
from pda_providers.embedding import EmbeddingRequest as EmbeddingRequest
from pda_providers.embedding import EmbeddingResult as EmbeddingResult
from pda_providers.embedding import EmbeddingTimeoutError as EmbeddingTimeoutError
from pda_providers.embedding import (
    UnsupportedEmbeddingModel as UnsupportedEmbeddingModel,
)
from pda_providers.embedding import (
    UnsupportedOnDeviceEmbeddingError as UnsupportedOnDeviceEmbeddingError,
)
from pda_providers.mock_embedding import MockEmbeddingProvider as MockEmbeddingProvider
from pda_providers.openai_embedding import (
    OpenAICompatibleEmbeddingProvider as OpenAICompatibleEmbeddingProvider,
)
