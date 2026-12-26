"""The checks that compare the answer of a question with the one that it probably wants.

Each gets the database with the tables, an empty one, the question, and what limits its time. It
returns what to change in the question, or an empty text.
"""

from __future__ import annotations

from hachi.tools._clock_questions import find_misread_clocks, find_misread_lengths
from hachi.tools._cut_dates import find_cut_dates
from hachi.tools._date_calculations import find_date_in_a_calculation
from hachi.tools._date_questions import find_misread_dates
from hachi.tools._dates_for_sqlite import find_unread_dates
from hachi.tools._days_beside_times import find_days_beside_times
from hachi.tools._days_without_signs import find_days_without_signs
from hachi.tools._dropped_rests import find_dropped_rests
from hachi.tools._empty_cells_first import find_empty_cells_first
from hachi.tools._last_days import find_early_ends
from hachi.tools._lost_orders import find_lost_orders
from hachi.tools._numbers_among_words import find_numbers_among_words
from hachi.tools._other_spellings import find_other_spellings
from hachi.tools._percent_factors import find_percent_as_a_factor
from hachi.tools._second_answer import find_lost_values
from hachi.tools._split_spellings import find_split_spellings
from hachi.tools._strftime_forms import find_wrong_forms
from hachi.tools._tiny_errors import find_tiny_errors
from hachi.tools._total_rows import find_total_rows
from hachi.tools._truth_values import find_counted_truth_value, find_hidden_truth_value
from hachi.tools._unlike_measures import find_sizes_by_letter
from hachi.tools._unlike_units import find_mixed_units
from hachi.tools._words_among_dates import find_words_among_dates
from hachi.tools._words_for_no_value import find_words_for_no_value

CHECKS = (
    find_wrong_forms,
    find_days_without_signs,
    find_date_in_a_calculation,
    find_misread_clocks,
    find_misread_lengths,
    find_lost_orders,
    find_mixed_units,
    find_sizes_by_letter,
    find_lost_values,
    find_misread_dates,
    find_cut_dates,
    find_unread_dates,
    find_words_among_dates,
    find_empty_cells_first,
    find_words_for_no_value,
    find_early_ends,
    find_days_beside_times,
    find_dropped_rests,
    find_other_spellings,
    find_split_spellings,
    find_total_rows,
    find_hidden_truth_value,
    find_counted_truth_value,
    find_percent_as_a_factor,
    find_tiny_errors,
    find_numbers_among_words,
)
# With a function at some places of a question, it can take ten times as long. So each of these gets
# no more time than the question itself.
BRIEF_CHECKS = frozenset(
    {
        find_wrong_forms,
        find_days_without_signs,
        find_mixed_units,
        find_sizes_by_letter,
        find_counted_truth_value,
        find_numbers_among_words,
    }
)
