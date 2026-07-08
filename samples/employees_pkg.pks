CREATE OR REPLACE PACKAGE employees_pkg AS

    -- Return the employee's full name.
    FUNCTION get_full_name(p_emp_id IN NUMBER) RETURN VARCHAR2;

    -- Give an employee a percentage raise.
    PROCEDURE give_raise(p_emp_id IN NUMBER, p_pct IN NUMBER);

END employees_pkg;
/
