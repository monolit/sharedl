package app.sharedl

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

object DownloadState {
    private const val MAX_LINES = 200
    val log = MutableStateFlow("")

    fun add(s: String) = log.update { current ->
        (current + s + "\n").lineSequence().toList()
            .takeLast(MAX_LINES).joinToString("\n")
    }
}
